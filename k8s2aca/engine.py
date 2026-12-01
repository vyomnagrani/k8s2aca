"""Deterministic, namespace-aware mapping with explicit semantic blockers."""

import hashlib
import math
import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from .inputs import InputError, Resource

APP_KINDS = {"Deployment", "ReplicaSet", "Pod", "StatefulSet", "DaemonSet"}
JOB_KINDS = {"Job", "CronJob"}
NATIVE_GROUPS = {"v1", "apps/v1", "batch/v1", "networking.k8s.io/v1", "autoscaling/v2",
                 "autoscaling/v1", "rbac.authorization.k8s.io/v1", "policy/v1",
                 "apiextensions.k8s.io/v1"}
WORKLOAD_APIS = {"Pod": "v1", **{k: "apps/v1" for k in APP_KINDS - {"Pod"}},
                 **{k: "batch/v1" for k in JOB_KINDS}}


def ref(resource: Resource) -> str:
    return f"{resource['kind']} {resource['metadata']['namespace']}/{resource['metadata']['name']}"


def optional_array(obj: Resource, key: str) -> list:
    value = obj.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        raise InputError(f"{key} must be an array or null.")
    return value


def optional_object(obj: Resource, key: str) -> Resource:
    value = obj.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise InputError(f"{key} must be an object or null.")
    return value


def azure_name(value: str) -> str:
    normalized = re.sub("[^a-z0-9-]", "-", value.lower())
    normalized = re.sub("-+", "-", normalized).strip("-")
    if not normalized or not normalized[0].isalpha():
        normalized = "app-" + normalized
    if normalized != value or len(normalized) > 32:
        normalized = normalized[:23].rstrip("-") + "-" + hashlib.sha256(value.encode()).hexdigest()[:8]
    return normalized


def quantity(value: Any, memory: bool = False) -> Decimal:
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)([a-zA-Z]*)", str(value))
    if not match:
        raise InputError("Invalid CPU/memory quantity; use positive numeric Kubernetes quantities.")
    number, suffix = match.groups()
    factors = {"": 1, "m": Decimal(".001"), "u": Decimal(".000001"), "n": Decimal(".000000001")}
    if memory:
        factors = {"": 1, "m": Decimal(".001"), **{s: 1024 ** i for i, s in enumerate(
            ("Ki", "Mi", "Gi", "Ti", "Pi", "Ei"), 1)}, **{s: 1000 ** i for i, s in enumerate(
                ("k", "M", "G", "T", "P", "E"), 1)}}
    if suffix not in factors:
        raise InputError("Unsupported CPU/memory quantity suffix.")
    try:
        result = Decimal(number) * factors[suffix]
    except InvalidOperation as exc:
        raise InputError("Invalid CPU/memory quantity.") from exc
    if not result.is_finite() or result < 0:
        raise InputError("Resource quantities must be finite and nonnegative.")
    result = result / Decimal(1024 ** 3) if memory else result
    if result > Decimal("1000000"):
        raise InputError("Resource quantity exceeds the parser's maximum of 1,000,000 cores or GiB.")
    return result


@dataclass
class Finding:
    severity: str
    code: str
    resource: str
    message: str
    action: str


@dataclass
class Assessment:
    workloads: list[Resource] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    inventory: list[Resource] = field(default_factory=list)
    required_secrets: dict[str, Resource] = field(default_factory=dict)
    service_mapping: list[Resource] = field(default_factory=list)

    @property
    def blocked(self) -> bool:
        return any(f.severity == "blocker" for f in self.findings)

    def report(self) -> Resource:
        return {
            "schemaVersion": "1.0",
            "status": "blocked" if self.blocked else "review-required",
            "deploymentReady": False,
            "hasBlockers": self.blocked,
            "summary": {level: sum(f.severity == level for f in self.findings)
                        for level in ("blocker", "warning", "info")},
            "inventory": self.inventory,
            "workloads": [{"source": w["source"], "name": w["name"], "type": w["type"]}
                          for w in self.workloads],
            "serviceMapping": self.service_mapping,
            "requiredSecrets": self.required_secrets,
            "findings": [asdict(f) for f in self.findings],
        }


class Converter:
    def __init__(self, resources: list[Resource], options: Resource | None = None):
        self.resources = resources
        self.options = options or {}
        self.result = Assessment()
        self.index = {(r["kind"], r["metadata"]["namespace"], r["metadata"]["name"]): r
                      for r in resources}
        self.current: Resource = {}
        self.bindings: dict[str, str] = {}
        self.used_services: set[str] = set()

    def finding(self, severity: str, code: str, message: str, action: str,
                resource: Resource | None = None):
        self.result.findings.append(Finding(severity, code, ref(resource or self.current), message, action))

    def unsupported_fields(self, obj: Resource, allowed: set[str], context: str):
        for key in sorted(set(obj) - allowed):
            self.finding("blocker", "UNMAPPED_FIELD", f"{context}.{key} is not translated.",
                         "Review this field and implement an equivalent or explicitly remove it from a migration copy.")

    def lookup(self, kind: str, name: str) -> Resource | None:
        return self.index.get((kind, self.current["metadata"]["namespace"], name))

    def secret(self, name: str, key: str) -> str:
        namespace = self.current["metadata"]["namespace"]
        identity = f"{namespace}/{name}/{key}"
        token = "s-" + hashlib.sha256(identity.encode()).hexdigest()[:24]
        self.bindings[token] = token
        self.result.required_secrets[token] = {"namespace": namespace, "secret": name, "key": key}
        return token

    def env(self, container: Resource) -> list[Resource]:
        values: dict[str, Resource] = {}
        for source in optional_array(container, "envFrom"):
            self.unsupported_fields(source, {"prefix", "configMapRef", "secretRef"}, "envFrom")
            for kind, field_name in (("ConfigMap", "configMapRef"), ("Secret", "secretRef")):
                if field_name not in source:
                    continue
                entry = source[field_name]
                self.unsupported_fields(entry, {"name", "optional"}, field_name)
                target = self.lookup(kind, entry["name"])
                if target is None:
                    self.finding("warning" if entry.get("optional") else "blocker", "MISSING_REFERENCE",
                                 f"{kind} for envFrom is absent.", "Include the referenced resource in the input.")
                    continue
                data = {**optional_object(target, "data"), **optional_object(target, "stringData")}
                for key in sorted(data):
                    name = source.get("prefix", "") + key
                    if kind == "ConfigMap" and not isinstance(data[key], str):
                        raise InputError("ConfigMap data values must be strings.")
                    values[name] = ({"name": name, "secretRef": self.secret(entry["name"], key)}
                                    if kind == "Secret" else {"name": name, "value": str(data[key])})
                    if kind == "ConfigMap" and ("$(" in data[key] or ".svc" in data[key]):
                        self.finding("blocker", "ENV_RUNTIME_SEMANTICS", "ConfigMap environment uses Kubernetes expansion or DNS.",
                                     "Replace Kubernetes references with explicit ACA endpoints/values.")
        for entry in optional_array(container, "env"):
            self.unsupported_fields(entry, {"name", "value", "valueFrom"}, "env")
            name = entry["name"]
            if "value" in entry:
                if not isinstance(entry["value"], str):
                    raise InputError("Environment values must be strings; quote numbers and booleans.")
                values[name] = {"name": name, "value": entry["value"]}
                if "$(" in entry["value"] or ".svc" in entry["value"]:
                    self.finding("blocker", "ENV_RUNTIME_SEMANTICS", "Environment expansion or Kubernetes DNS detected.",
                                 "Replace Kubernetes DNS/$(VAR) references with ACA endpoints or explicit values.")
                continue
            src = entry.get("valueFrom", {})
            if len(src) != 1 or not set(src) <= {"configMapKeyRef", "secretKeyRef"}:
                self.finding("blocker", "DOWNWARD_API", "An environment value uses an unsupported valueFrom.",
                             "Provide an explicit value; the Kubernetes downward API does not exist in ACA.")
                continue
            field_name = next(iter(src))
            target_ref = src[field_name]
            self.unsupported_fields(target_ref, {"name", "key", "optional"}, field_name)
            kind = "Secret" if field_name == "secretKeyRef" else "ConfigMap"
            target = self.lookup(kind, target_ref["name"])
            key = target_ref["key"]
            data = {**optional_object(target, "data"), **optional_object(target, "stringData")} if target else {}
            if key not in data:
                self.finding("warning" if target_ref.get("optional") else "blocker", "MISSING_REFERENCE",
                             f"{kind} or requested key is absent.", "Include the dependency or replace the reference.")
                continue
            if kind == "ConfigMap" and not isinstance(data[key], str):
                raise InputError("ConfigMap data values must be strings.")
            values[name] = ({"name": name, "secretRef": self.secret(target_ref["name"], key)}
                            if kind == "Secret" else {"name": name, "value": str(data[key])})
            if kind == "ConfigMap" and ("$(" in data[key] or ".svc" in data[key]):
                self.finding("blocker", "ENV_RUNTIME_SEMANTICS", "ConfigMap environment uses Kubernetes expansion or DNS.",
                             "Replace Kubernetes references with explicit ACA endpoints/values.")
        return list(values.values())

    def probes(self, container: Resource) -> list[Resource]:
        probes = []
        for key, probe_type in (("livenessProbe", "Liveness"), ("readinessProbe", "Readiness"),
                                ("startupProbe", "Startup")):
            if container.get(key) is None:
                continue
            source = container[key]
            self.unsupported_fields(source, {"httpGet", "tcpSocket", "initialDelaySeconds", "periodSeconds",
                                            "timeoutSeconds", "successThreshold", "failureThreshold"}, key)
            handler = "httpGet" if "httpGet" in source else "tcpSocket" if "tcpSocket" in source else None
            if handler is None:
                self.finding("blocker", "PROBE_HANDLER", "Exec/gRPC probes cannot be translated.",
                             "Expose an HTTP or TCP health endpoint.")
                continue
            probe = {k: v for k, v in source.items() if k not in {"httpGet", "tcpSocket", "exec", "grpc"}}
            probe["type"] = probe_type
            action = dict(source[handler])
            self.unsupported_fields(action, {"port", "path", "scheme", "httpHeaders", "host"}, key)
            action["port"] = self.resolve_port(action["port"], [container])
            invalid = False
            for timing, low, high in (("initialDelaySeconds", 0, 60), ("periodSeconds", 1, 240),
                                       ("timeoutSeconds", 1, 240), ("failureThreshold", 1, 10),
                                       ("successThreshold", 1, 10)):
                if timing in probe and (isinstance(probe[timing], bool)
                                        or not isinstance(probe[timing], int)):
                    raise InputError(f"{key}.{timing} must be an integer.")
                if timing in probe and not low <= probe[timing] <= high:
                    invalid = True
                    self.finding("blocker", "PROBE_RANGE", f"{key}.{timing} exceeds the selected ACA API range.",
                                 "The probe is omitted from the draft. Design and test an ACA-compatible probe "
                                 "without assuming the Kubernetes startup or failure budget is preserved.")
            if invalid:
                continue
            if probe.get("initialDelaySeconds") == 0:
                probe.pop("initialDelaySeconds")
            probe[handler] = action
            probes.append(probe)
        return probes

    def resolve_port(self, port: Any, containers: list[Resource]) -> int:
        if isinstance(port, str):
            candidates = {p["containerPort"] for c in containers for p in optional_array(c, "ports")
                          if p.get("name") == port}
            if len(candidates) != 1:
                raise InputError("Named port cannot be resolved uniquely against selected pod containers.")
            port = candidates.pop()
        if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
            raise InputError("Ports must resolve to an integer from 1 to 65535.")
        return port

    def container(self, source: Resource, init: bool = False) -> Resource:
        self.unsupported_fields(source, {"name", "image", "command", "args", "env", "envFrom", "resources",
                                        "ports", "volumeMounts", "livenessProbe", "readinessProbe",
                                        "startupProbe", "imagePullPolicy", "terminationMessagePath",
                                        "terminationMessagePolicy"}, "container")
        if not isinstance(source.get("image"), str) or not source["image"]:
            raise InputError("Every container needs a nonempty image.")
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", source.get("name", "")):
            raise InputError("Container names must contain lowercase letters, digits, and internal hyphens.")
        target: Resource = {"name": source["name"], "image": source["image"]}
        for key in ("command", "args"):
            if key in source:
                if not isinstance(source[key], list) or not all(isinstance(v, str) for v in source[key]):
                    raise InputError("Container command and args must be arrays of strings.")
                target[key] = source[key]
                if any("$(" in v or ".svc" in v for v in source[key]):
                    self.finding("blocker", "COMMAND_RUNTIME_SEMANTICS", "Command uses Kubernetes expansion or DNS.",
                                 "Replace Kubernetes-specific arguments with explicit ACA values.")
        target["env"] = self.env(source)
        resources = optional_object(source, "resources")
        limits = optional_object(resources, "limits")
        requests = optional_object(resources, "requests")
        self.unsupported_fields(resources, {"limits", "requests"}, "resources")
        for fields in (limits, requests):
            if set(fields) - {"cpu", "memory"}:
                self.finding("blocker", "EXTENDED_RESOURCES", "GPU, ephemeral-storage, or extended resources requested.",
                             "Choose a supported workload profile and implement its resource configuration; never fall back to CPU.")
        cpu = max([quantity(s["cpu"]) for s in (limits, requests) if "cpu" in s] or [Decimal(".25")])
        memory = max([quantity(s["memory"], True) for s in (limits, requests) if "memory" in s] or [Decimal(".5")])
        units = max(1, math.ceil(max(cpu * 4, memory * 2)))
        target["resources"] = {"cpu": units / 4, "memory": f"{units / 2:g}Gi"}
        if units > 16:
            self.finding("blocker", "WORKLOAD_PROFILE", "Container exceeds the generated Consumption profile.",
                         "Size and provision a Dedicated/GPU profile; generated defaults cannot satisfy this workload.")
        if cpu != Decimal(units) / 4 or memory != Decimal(units) / 2:
            self.finding("warning", "RESOURCE_ROUNDING", "CPU/memory rounded up to a Consumption-compatible pair.",
                         "Review cost and load-test; Kubernetes requests/limits do not have identical ACA semantics.")
        for port in optional_array(source, "ports"):
            self.unsupported_fields(port, {"name", "containerPort", "protocol"}, "container.ports")
            if port.get("protocol", "TCP") != "TCP":
                self.finding("blocker", "UDP_PORT", "UDP/SCTP ports are not supported by this target.",
                             "Keep this endpoint on AKS or redesign its transport.")
        for mount in optional_array(source, "volumeMounts"):
            self.unsupported_fields(mount, {"name", "mountPath", "subPath", "readOnly"}, "volumeMount")
            target.setdefault("volumeMounts", []).append({
                "volumeName": mount["name"], "mountPath": mount["mountPath"],
                **({"subPath": mount["subPath"]} if "subPath" in mount else {})})
            if mount.get("readOnly"):
                self.finding("blocker", "READ_ONLY_MOUNT", "Per-container readOnly mount semantics are not translated.",
                             "Validate the target storage's read-only behavior and access controls.")
        probes = self.probes(source)
        if probes:
            if init:
                self.finding("blocker", "INIT_PROBES", "Init-container probes cannot be emitted.",
                             "Remove probes from the init container after reviewing startup behavior.")
            else:
                target["probes"] = probes
        if source.get("imagePullPolicy") or source.get("terminationMessagePath") or source.get("terminationMessagePolicy"):
            self.finding("warning", "CONTAINER_LIFECYCLE", "Image pull/termination-message settings are not carried over.",
                         "Pin immutable image digests and validate ACA logs and revision lifecycle.")
        return target

    def volumes(self, pod: Resource) -> list[Resource]:
        result = []
        for volume in optional_array(pod, "volumes"):
            if set(volume) == {"name", "emptyDir"} and not volume["emptyDir"]:
                result.append({"name": volume["name"], "storageType": "EmptyDir"})
            elif set(volume) == {"name", "secret"}:
                source = volume["secret"]
                self.unsupported_fields(source, {"secretName", "items"}, "volume.secret")
                secret = self.lookup("Secret", source["secretName"])
                if secret is None:
                    self.finding("blocker", "MISSING_REFERENCE", "Secret volume dependency is absent.",
                                 "Include the Secret resource; its values will not be exported.")
                    continue
                data = {**optional_object(secret, "data"), **optional_object(secret, "stringData")}
                items = source.get("items", [{"key": k, "path": k} for k in sorted(data)])
                entries = []
                for item in items:
                    self.unsupported_fields(item, {"key", "path"}, "volume.secret.items")
                    if item["key"] not in data:
                        self.finding("blocker", "MISSING_REFERENCE", "Secret volume key is absent.",
                                     "Include every referenced secret key.")
                        continue
                    entries.append({"secretRef": self.secret(source["secretName"], item["key"]), "path": item["path"]})
                result.append({"name": volume["name"], "storageType": "Secret", "secrets": entries})
            else:
                self.finding("blocker", "VOLUME_REDESIGN", "A volume requires storage or application redesign.",
                             "Use Azure Files with environment storage for shared files; use a managed database for state. "
                             "ConfigMap files need image/init-container materialization or App Configuration SDK changes. "
                             "hostPath, CSI, projected volumes, and PVCs cannot be copied to ACA.")
        return result

    def ingress(self, workload: Resource, pod_labels: Resource, containers: list[Resource]) -> Resource | None:
        matches = []
        for service in self.resources:
            if service["kind"] != "Service" or service["apiVersion"] != "v1":
                continue
            if service["metadata"]["namespace"] != workload["metadata"]["namespace"]:
                continue
            selector = service.get("spec", {}).get("selector", {})
            if selector and all(pod_labels.get(k) == v for k, v in selector.items()):
                matches.append(service)
                self.used_services.add(ref(service))
        if not matches:
            return None
        if len(matches) > 1:
            self.finding("blocker", "MULTIPLE_SERVICES", "Multiple Services select this workload.",
                         "Consolidate endpoints or explicitly design ACA additional port mappings.")
        service = matches[0]
        spec = service.get("spec", {})
        self.unsupported_fields(spec, {"selector", "ports", "type", "clusterIP", "clusterIPs", "ipFamilies",
                                      "ipFamilyPolicy", "internalTrafficPolicy", "sessionAffinity"}, "Service.spec")
        if spec.get("type", "ClusterIP") not in {"ClusterIP", "LoadBalancer", "NodePort", "ExternalName"}:
            raise InputError("Unrecognized Kubernetes Service type.")
        ports = spec.get("ports", [])
        if len(ports) != 1 or spec.get("type") == "ExternalName" or spec.get("clusterIP") == "None":
            self.finding("blocker", "SERVICE_TOPOLOGY", "Headless, ExternalName, or multi-port Service needs redesign.",
                         "Use ACA service discovery or explicitly configure TCP/additional ports; preserve client behavior.")
            return None
        port = ports[0]
        self.unsupported_fields(port, {"name", "port", "targetPort", "protocol", "appProtocol", "nodePort"}, "Service.port")
        if port.get("protocol", "TCP") != "TCP":
            self.finding("blocker", "SERVICE_PROTOCOL", "Only TCP-based ingress can be generated.", "Redesign UDP/SCTP endpoints.")
        if port.get("appProtocol") == "https":
            self.finding("blocker", "BACKEND_TLS", "HTTPS backend transport is not equivalent to ACA HTTP ingress.",
                         "Design end-to-end TLS explicitly; do not silently terminate TLS and change the backend protocol.")
        service_key = f"{service['metadata']['namespace']}/{service['metadata']['name']}"
        transport = self.options.get("serviceTransports", {}).get(service_key)
        if transport is None:
            transport = "http" if port.get("appProtocol") == "http" else (
                "http2" if port.get("appProtocol") in {"kubernetes.io/h2c", "http2"} else "tcp")
            if transport == "tcp":
                self.finding("warning", "TRANSPORT_REVIEW", "Service has no explicit HTTP appProtocol; TCP chosen conservatively.",
                             f"Set serviceTransports['{service_key}'] to http, http2, or tcp in --options.")
        external = spec.get("type", "ClusterIP") in {"LoadBalancer", "NodePort"}
        if external:
            self.finding("warning", "PUBLIC_INGRESS", "A public Kubernetes Service maps to external ACA ingress.",
                         "Review public exposure, TLS, authentication, and environment networking before deployment.")
        if external and transport == "tcp":
            self.finding("blocker", "EXTERNAL_TCP", "External TCP requires explicit environment and exposed-port design.",
                         "Configure VNet/workload-profile networking and a unique exposedPort; no public TCP is inferred.")
        if spec.get("sessionAffinity", "None") != "None" or spec.get("internalTrafficPolicy", "Cluster") != "Cluster":
            self.finding("blocker", "SERVICE_POLICY", "Service affinity/traffic policy has no direct mapping.",
                         "Redesign routing and validate connection affinity.")
        target_port = self.resolve_port(port.get("targetPort", port["port"]), containers)
        app_name = azure_name(f"{workload['metadata']['namespace']}-{workload['metadata']['name']}")
        self.result.service_mapping.append({"source": ref(service), "app": app_name, "transport": transport,
                                           "targetPort": target_port, "external": external})
        self.finding("warning", "SERVICE_DNS", "Kubernetes Service DNS and service-port aliases are not preserved.",
                     f"Update clients to ACA app '{app_name}'; HTTP ingress listens on 80/443, TCP on its configured port.")
        return {"external": external, "targetPort": target_port,
                "transport": "auto" if transport == "http" else transport, "allowInsecure": False}

    def autoscaling(self, resource: Resource, template: Resource):
        autoscalers = [
            r for r in self.resources if r["kind"] == "HorizontalPodAutoscaler"
            and r["apiVersion"] in {"autoscaling/v1", "autoscaling/v2"}
            and r["metadata"]["namespace"] == resource["metadata"]["namespace"]
            and r.get("spec", {}).get("scaleTargetRef", {}).get("name") == resource["metadata"]["name"]
            and r.get("spec", {}).get("scaleTargetRef", {}).get("kind") == resource["kind"]
        ]
        if not autoscalers:
            return
        if len(autoscalers) != 1:
            self.finding("blocker", "MULTIPLE_AUTOSCALERS", "Multiple HPAs target this workload.",
                         "Select one unambiguous scaling policy.")
            return
        hpa = autoscalers[0]
        spec = hpa.get("spec", {})
        target_ref = spec.get("scaleTargetRef", {})
        self.unsupported_fields(target_ref, {"apiVersion", "kind", "name"}, "HPA.scaleTargetRef")
        if target_ref.get("apiVersion", "apps/v1") != resource["apiVersion"]:
            self.finding("blocker", "HPA_TARGET_API", "HPA target API version does not match the workload.",
                         "Resolve the target API version before generating a scale policy.")
        self.unsupported_fields(spec, {"scaleTargetRef", "minReplicas", "maxReplicas", "metrics",
                                      "targetCPUUtilizationPercentage"}, "HPA.spec")
        minimum, maximum = spec.get("minReplicas", 1), spec.get("maxReplicas")
        if any(isinstance(v, bool) or not isinstance(v, int) for v in (minimum, maximum)):
            raise InputError("HPA min/max replicas must be integers.")
        if not 1 <= minimum <= maximum <= 300:
            self.finding("blocker", "HPA_RANGE", "HPA bounds are outside this converter's supported range.",
                         "Choose minReplicas >= 1 and maxReplicas <= 300 for CPU/memory scaling.")
        metrics = spec.get("metrics", [])
        if hpa["apiVersion"] == "autoscaling/v1":
            metrics = [{"type": "Resource", "resource": {"name": "cpu", "target": {
                "type": "Utilization", "averageUtilization": spec.get("targetCPUUtilizationPercentage", 80)}}}]
        rules = []
        for metric in metrics:
            data = metric.get("resource", {})
            target = data.get("target", {})
            if (set(metric) != {"type", "resource"} or metric.get("type") != "Resource"
                    or set(data) != {"name", "target"} or data.get("name") not in {"cpu", "memory"}
                    or set(target) != {"type", "averageUtilization"} or target.get("type") != "Utilization"):
                self.finding("blocker", "HPA_METRIC", "Only CPU/memory resource utilization HPA metrics are translated.",
                             "Design an explicit ACA/KEDA rule for external, object, custom, or absolute-value metrics.")
                continue
            value = target["averageUtilization"]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise InputError("HPA utilization must be a positive integer.")
            rules.append({"name": f"{data['name']}-utilization",
                          "custom": {"type": data["name"], "metadata": {"type": "Utilization", "value": str(value)}}})
        if not rules:
            self.finding("blocker", "HPA_METRIC", "No translatable HPA metrics found.",
                         "Supply a supported metric or design ACA scale rules.")
        template["scale"] = {"minReplicas": minimum, "maxReplicas": maximum, "rules": rules}
        self.finding("warning", "HPA_BASELINE", "HPA mapped to ACA/KEDA; utilization uses the target resource allocation.",
                     "Load-test scaling thresholds after CPU/memory rounding; Kubernetes requests and ACA allocations differ.",
                     hpa)

    def workload(self, resource: Resource):
        self.current = resource
        self.bindings = {}
        kind = resource["kind"]
        spec = resource.get("spec", {})
        if kind == "CronJob":
            self.unsupported_fields(spec, {"schedule", "jobTemplate", "concurrencyPolicy", "suspend",
                                          "successfulJobsHistoryLimit", "failedJobsHistoryLimit",
                                          "timeZone", "startingDeadlineSeconds"}, "CronJob.spec")
            if spec.get("suspend") or spec.get("concurrencyPolicy", "Allow") != "Allow" or spec.get("startingDeadlineSeconds"):
                self.finding("blocker", "CRON_POLICY", "CronJob suspension/concurrency/deadline semantics need redesign.",
                             "Implement execution coordination or retain the workload on AKS.")
            if spec.get("timeZone", "Etc/UTC") not in {"Etc/UTC", "UTC"}:
                self.finding("blocker", "CRON_TIMEZONE", "ACA schedules use UTC.", "Convert schedule and daylight-saving behavior explicitly.")
            job_spec = spec.get("jobTemplate", {}).get("spec", {})
            pod_template = job_spec.get("template", {})
        elif kind == "Pod":
            job_spec = {}
            pod_template = resource
        else:
            job_spec = spec if kind == "Job" else {}
            pod_template = spec.get("template", {})
        if kind == "CronJob":
            self.unsupported_fields(spec.get("jobTemplate", {}), {"metadata", "spec"}, "CronJob.jobTemplate")
            self.annotations({"kind": kind, "metadata": {
                **resource["metadata"], "annotations": spec.get("jobTemplate", {}).get("metadata", {}).get("annotations", {})}})
        self.unsupported_fields(pod_template, {"metadata", "spec"} if kind != "Pod" else
                                {"apiVersion", "kind", "metadata", "spec", "status"}, "podTemplate")
        if kind in JOB_KINDS:
            self.unsupported_fields(job_spec, {"template", "parallelism", "completions", "backoffLimit",
                                              "activeDeadlineSeconds", "ttlSecondsAfterFinished"}, "Job.spec")
        elif kind != "Pod":
            self.unsupported_fields(spec, {"replicas", "selector", "template", "strategy", "revisionHistoryLimit",
                                          "progressDeadlineSeconds", "minReadySeconds", "paused"}, f"{kind}.spec")
            if any(k in spec for k in ("strategy", "minReadySeconds", "progressDeadlineSeconds", "paused")):
                self.finding("blocker", "ROLLOUT_POLICY", "Kubernetes rollout settings are not equivalent to ACA revisions.",
                             "Design ACA revision/traffic behavior; remove source rollout settings only after review.")
        pod = pod_template.get("spec", {})
        self.unsupported_fields(pod, {"containers", "initContainers", "volumes", "restartPolicy",
                                      "terminationGracePeriodSeconds", "dnsPolicy", "schedulerName",
                                      "serviceAccountName", "serviceAccount", "automountServiceAccountToken",
                                      "imagePullSecrets"}, "Pod.spec")
        if kind in {"StatefulSet", "DaemonSet"}:
            self.finding("blocker", "WORKLOAD_SEMANTICS", f"{kind} scheduling/identity semantics cannot run on ACA.",
                         "Move state to a managed data service or Azure Files; retain node agents/operators on AKS.")
        if pod.get("serviceAccountName", pod.get("serviceAccount", "default")) != "default":
            self.finding("blocker", "WORKLOAD_IDENTITY", "Kubernetes service accounts/RBAC cannot authorize ACA.",
                         "Assign managed identity and least-privilege Azure roles; replace Kubernetes API dependencies.")
        if pod.get("automountServiceAccountToken"):
            self.finding("blocker", "KUBERNETES_API", "A Kubernetes API token is requested.",
                         "Remove the cluster API dependency or keep this component on AKS.")
        if pod.get("imagePullSecrets"):
            self.finding("blocker", "PRIVATE_REGISTRY", "Private registry authentication needs explicit Azure configuration.",
                         "Configure ACA registry identity and AcrPull; no Kubernetes registry credentials are copied.")
        if pod.get("dnsPolicy", "ClusterFirst") not in {"ClusterFirst", "Default"}:
            self.finding("blocker", "POD_DNS", "Custom pod DNS policy is not translated.", "Design environment/VNet DNS explicitly.")
        if pod.get("schedulerName", "default-scheduler") != "default-scheduler":
            self.finding("blocker", "SCHEDULER", "Custom scheduler requested.", "Retain this workload on AKS or remove the dependency.")
        if kind not in JOB_KINDS and pod.get("restartPolicy", "Always") != "Always":
            self.finding("blocker", "RESTART_POLICY", "Non-Always restart policy requires job semantics.",
                         "Use a Job input or redesign the workload lifecycle.")
        self.annotations(resource)
        if pod_template is not resource:
            self.annotations({"kind": resource["kind"], "metadata": {
                **resource["metadata"], "annotations": pod_template.get("metadata", {}).get("annotations", {})}})
        containers = optional_array(pod, "containers")
        if not containers:
            raise InputError(f"{ref(resource)} has no containers.")
        all_sources = containers + optional_array(pod, "initContainers")
        container_names = [c.get("name") for c in all_sources]
        if len(set(container_names)) != len(container_names):
            raise InputError("Container and init-container names must be unique within a workload.")
        volume_names = [v.get("name") for v in optional_array(pod, "volumes")]
        if len(set(volume_names)) != len(volume_names):
            raise InputError("Volume names must be unique within a workload.")
        template: Resource = {"containers": [self.container(c) for c in containers]}
        if pod.get("initContainers"):
            template["initContainers"] = [self.container(c, True) for c in pod["initContainers"]]
        all_containers = template["containers"] + template.get("initContainers", [])
        if sum(c["resources"]["cpu"] for c in all_containers) > 4:
            self.finding("blocker", "POD_RESOURCE_TOTAL", "Pod container allocations exceed the Consumption envelope.",
                         "Choose and generate a suitable Dedicated workload profile.")
        volumes = self.volumes(pod)
        if volumes:
            template["volumes"] = volumes
        names = {v["name"] for v in volumes}
        for container in all_containers:
            retained = []
            for mount in container.get("volumeMounts", []):
                if mount["volumeName"] in names:
                    retained.append(mount)
                else:
                    self.finding("blocker", "UNRESOLVED_VOLUME",
                                 f"Container {container['name']} mount for volume {mount['volumeName']} is omitted "
                                 "because that volume is not emitted for ACA.",
                                 "Resolve storage redesign and restore the mount before using this draft.")
            if retained:
                container["volumeMounts"] = retained
            else:
                container.pop("volumeMounts", None)
        configuration: Resource = {}
        if kind in JOB_KINDS:
            configuration.update({"triggerType": "Schedule" if kind == "CronJob" else "Manual",
                                  "replicaTimeout": job_spec.get("activeDeadlineSeconds", 1800),
                                  "replicaRetryLimit": job_spec.get("backoffLimit", 6)})
            trigger = {"parallelism": job_spec.get("parallelism", 1),
                       "replicaCompletionCount": job_spec.get("completions", 1)}
            if trigger["replicaCompletionCount"] != trigger["parallelism"]:
                self.finding("blocker", "JOB_COMPLETIONS", "Kubernetes total completions differ from ACA per-execution parallelism.",
                             "Design an explicit work queue or align completion/parallelism semantics.")
            if kind == "CronJob":
                schedule = spec.get("schedule", "")
                if not isinstance(schedule, str) or len(schedule.split()) != 5:
                    raise InputError("Cron schedules must have five UTC fields.")
                trigger["cronExpression"] = schedule
            configuration["scheduleTriggerConfig" if kind == "CronJob" else "manualTriggerConfig"] = trigger
            self.finding("warning", "JOB_EXECUTION", "Jobs are generated but never executed by this tool.",
                         "Review retry idempotency, timeout, schedule and job-history retention; manually start one-off jobs.")
            resource_type = "Microsoft.App/jobs"
        else:
            replicas = spec.get("replicas", 1) if kind != "Pod" else 1
            if isinstance(replicas, bool) or not isinstance(replicas, int) or not 0 <= replicas <= 300:
                raise InputError("Replica count must be an integer from 0 to 300.")
            template["scale"] = {"minReplicas": replicas, "maxReplicas": max(replicas, 10)}
            self.autoscaling(resource, template)
            configuration["activeRevisionsMode"] = "Single"
            ingress = self.ingress(resource, pod_template.get("metadata", {}).get("labels", {}), containers)
            if ingress:
                configuration["ingress"] = ingress
            if not ingress and template["scale"]["minReplicas"] == 0 and not template["scale"].get("rules"):
                self.finding("blocker", "NO_SCALE_TRIGGER", "Zero replicas without ingress or a scale trigger cannot activate.",
                             "Set minReplicas above zero or implement an event scale rule.")
            if "terminationGracePeriodSeconds" in pod:
                template["terminationGracePeriodSeconds"] = pod["terminationGracePeriodSeconds"]
                if not 0 <= pod["terminationGracePeriodSeconds"] <= 600:
                    self.finding("blocker", "TERMINATION_RANGE", "Termination grace period is outside the ACA range.",
                                 "Choose an ACA-supported shutdown interval and test graceful termination.")
            resource_type = "Microsoft.App/containerApps"
        if kind in JOB_KINDS and "terminationGracePeriodSeconds" in pod:
            self.finding("blocker", "JOB_TERMINATION", "Job termination grace period is not mapped by this target API.",
                         "Review job timeout and shutdown behavior.")
        name = azure_name(f"{resource['metadata']['namespace']}-{resource['metadata']['name']}")
        if any(w["name"] == name for w in self.result.workloads):
            raise InputError("Workload names collide after Azure normalization; rename inputs.")
        used_secrets = {e["secretRef"] for c in all_containers for e in c["env"] if "secretRef" in e}
        used_secrets.update(s["secretRef"] for v in volumes for s in v.get("secrets", []))
        self.result.workloads.append({"source": ref(resource), "name": name, "type": resource_type,
                                      "properties": {"configuration": configuration, "template": template,
                                                     "workloadProfileName": "Consumption"},
                                      "secretBindings": [{"name": k, "parameter": v} for k, v in sorted(self.bindings.items())
                                                         if k in used_secrets]})

    def annotations(self, resource: Resource):
        for key in optional_object(optional_object(resource, "metadata"), "annotations"):
            if key in {"kubectl.kubernetes.io/last-applied-configuration", "deployment.kubernetes.io/revision"}:
                continue
            if key.startswith(("meta.helm.sh/", "helm.sh/")) and key not in {"helm.sh/hook", "helm.sh/resource-policy"}:
                continue
            self.finding("blocker", "ANNOTATION_REVIEW", "A potentially behavioral annotation is not translated.",
                         "Review source annotations locally, especially Helm hooks, ingress controllers, Dapr, and service meshes.",
                         resource)

    def convert(self) -> Assessment:
        for resource in self.resources:
            self.result.inventory.append({"resource": ref(resource), "apiVersion": resource["apiVersion"]})
            if WORKLOAD_APIS.get(resource["kind"]) == resource["apiVersion"]:
                self.workload(resource)
        for resource in self.resources:
            self.current = resource
            kind = resource["kind"]
            if resource["apiVersion"] not in NATIVE_GROUPS:
                self.finding("blocker", "CUSTOM_RESOURCE", "Custom resource/controller behavior cannot be inferred.",
                             "Identify the owning operator and its data-plane behavior. Replace it with an Azure service, "
                             "generate reviewed IaC, or retain it on AKS; a CRD is not a deployable container.")
            elif WORKLOAD_APIS.get(kind) == resource["apiVersion"]:
                continue
            elif kind == "ConfigMap":
                self.finding("info", "CONFIGURATION", "Referenced ConfigMap environment values are resolved at conversion time.",
                             "For dynamic configuration use Azure App Configuration SDK/provider and managed identity; "
                             "creating a store alone does not preserve mounted files or refresh behavior.")
                if resource.get("binaryData"):
                    self.finding("blocker", "BINARY_CONFIG", "ConfigMap binaryData is not translated.",
                                 "Materialize required files in an image or reviewed initialization process.")
            elif kind == "Secret":
                self.finding("info", "SECRET_EXTERNALIZED", "Secret payloads are never copied to outputs.",
                             "Supply required values through secure Bicep parameters or replace bindings with Key Vault references.")
            elif kind == "Service":
                if ref(resource) not in self.used_services:
                    self.finding("blocker", "UNMATCHED_SERVICE", "Service does not select a converted workload.",
                                 "Include its workload, resolve selectors, or configure an explicit external dependency.")
            elif kind == "Namespace":
                self.finding("warning", "NAMESPACE_ISOLATION", "Namespaces become app-name prefixes, not security boundaries.",
                             "Use separate ACA environments/subscriptions for isolation where required.")
            elif kind == "Ingress":
                self.finding("blocker", "INGRESS_ROUTING", "Ingress hosts, paths, TLS and controller policies require a routing design.",
                             "Use ACA ingress for simple endpoints; design Front Door + WAF for global host/path routing "
                             "or API Management for API policies. Configure certificates, DNS and origin restrictions explicitly.")
            elif kind == "NetworkPolicy":
                self.finding("blocker", "NETWORK_ISOLATION", "Kubernetes pod-level network policy has no equivalent here.",
                             "Use separate environments, VNet/NSG/firewall/private endpoints and workload identity. "
                             "Front Door/APIM do not replace east-west NetworkPolicy; retain AKS if isolation cannot be preserved.")
            elif kind == "HorizontalPodAutoscaler":
                target = resource.get("spec", {}).get("scaleTargetRef", {})
                if not any(w["source"] == f"{target.get('kind')} {resource['metadata']['namespace']}/{target.get('name')}"
                           for w in self.result.workloads if w["type"] == "Microsoft.App/containerApps"):
                    self.finding("blocker", "AUTOSCALING_TARGET", "HPA does not target a converted Container App.",
                                 "Include the target workload and use autoscaling/v1 or autoscaling/v2.")
            elif kind in {"CustomResourceDefinition", "PersistentVolumeClaim", "PersistentVolume", "StorageClass",
                          "ServiceAccount", "Role", "RoleBinding", "ClusterRole", "ClusterRoleBinding",
                          "PodDisruptionBudget", "IngressClass"}:
                self.finding("blocker", "PLATFORM_DEPENDENCY", f"{kind} is a platform dependency, not an ACA resource.",
                             "Review storage, operator, identity or availability requirements; use managed Azure services "
                             "with reviewed IaC or keep this dependency on AKS.")
            else:
                self.finding("blocker", "UNSUPPORTED_RESOURCE", "Resource kind/API is not implemented by this converter.",
                             "Design an Azure equivalent or retain the component on Kubernetes.")
            if kind not in {"Secret", "ConfigMap"}:
                self.annotations(resource)
        if not self.result.workloads:
            self.current = self.resources[0]
            self.finding("blocker", "NO_WORKLOADS", "No supported pod workloads were found.",
                         "Include Deployments, Pods, ReplicaSets, Jobs or CronJobs, not only cluster infrastructure.")
        for service_ref in sorted({m["source"] for m in self.result.service_mapping}):
            targets = [m for m in self.result.service_mapping if m["source"] == service_ref]
            if len(targets) > 1:
                self.result.findings.append(Finding(
                    "blocker", "SHARED_SERVICE", service_ref,
                    "One Service selects multiple converted workloads; its shared load-balancing endpoint is not preserved.",
                    "Consolidate workloads or explicitly design a shared routing tier before changing callers."))
        used_secret_tokens = {s["parameter"] for w in self.result.workloads for s in w["secretBindings"]}
        self.result.required_secrets = {k: v for k, v in self.result.required_secrets.items() if k in used_secret_tokens}
        supplied = set(self.options.get("serviceTransports", {}))
        available = {f"{r['metadata']['namespace']}/{r['metadata']['name']}"
                     for r in self.resources if r["kind"] == "Service"}
        if supplied - available:
            raise InputError("serviceTransports contains a Service not present in the input.")
        return self.result


def convert(resources: list[Resource], options: Resource | None = None) -> Assessment:
    try:
        return Converter(resources, options).convert()
    except (KeyError, TypeError, AttributeError) as exc:
        raise InputError("Malformed Kubernetes object structure; validate the input with kubectl --dry-run=client.") from exc
