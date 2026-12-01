import copy
import json
import unittest
from pathlib import Path

from k8s2aca.engine import convert
from k8s2aca.inputs import InputError, parse

ROOT = Path(__file__).resolve().parents[1]


def deployment(name="web", namespace="default"):
    return {
        "apiVersion": "apps/v1", "kind": "Deployment",
        "metadata": {"name": name, "namespace": namespace},
        "spec": {"replicas": 2, "template": {"metadata": {"labels": {"app": name}},
                 "spec": {"containers": [{"name": "web", "image": "nginx:1.27",
                          "resources": {"requests": {"cpu": "250m", "memory": "512Mi"}}}]}}},
    }


def service(name="web", namespace="default"):
    return {"apiVersion": "v1", "kind": "Service", "metadata": {"name": name, "namespace": namespace},
            "spec": {"selector": {"app": name}, "ports": [{"port": 80, "targetPort": 8080, "appProtocol": "http"}]}}


class ConversionTests(unittest.TestCase):
    def test_optional_null_collections_are_treated_as_absent(self):
        app = deployment()
        app["metadata"]["annotations"] = None
        app["spec"]["template"]["metadata"]["annotations"] = None
        pod = app["spec"]["template"]["spec"]
        pod["volumes"] = None
        pod["initContainers"] = None
        pod["containers"][0].update({"env": None, "envFrom": None, "volumeMounts": None})
        result = convert([app])
        self.assertFalse(result.blocked)
        template = result.workloads[0]["properties"]["template"]
        self.assertEqual(template["containers"][0]["env"], [])
        self.assertNotIn("volumeMounts", template["containers"][0])
        self.assertNotIn("volumes", template)

    def test_invalid_optional_collection_type_is_not_silently_discarded(self):
        app = deployment()
        app["spec"]["template"]["spec"]["containers"][0]["env"] = {}
        with self.assertRaisesRegex(InputError, "env.*array"):
            convert([app])

    def test_null_secret_data_and_container_resources_are_empty(self):
        app = deployment()
        container = app["spec"]["template"]["spec"]["containers"][0]
        container["resources"] = None
        container["envFrom"] = [{"secretRef": {"name": "creds"}}]
        secret = {"apiVersion": "v1", "kind": "Secret",
                  "metadata": {"name": "creds", "namespace": "default"},
                  "data": None, "stringData": {"TOKEN": "do-not-export"}}
        result = convert([app, secret])
        self.assertFalse(result.blocked)
        env = result.workloads[0]["properties"]["template"]["containers"][0]["env"]
        self.assertEqual(env[0]["name"], "TOKEN")
        self.assertIn("secretRef", env[0])

    def test_invalid_probe_is_omitted_but_reported(self):
        app = deployment()
        container = app["spec"]["template"]["spec"]["containers"][0]
        container["startupProbe"] = {"httpGet": {"port": 8080}, "failureThreshold": 30}
        container["readinessProbe"] = {"tcpSocket": {"port": 8080}, "failureThreshold": 3}
        result = convert([app])
        self.assertTrue(result.blocked)
        self.assertIn("PROBE_RANGE", [f.code for f in result.findings])
        probes = result.workloads[0]["properties"]["template"]["containers"][0]["probes"]
        self.assertEqual([probe["type"] for probe in probes], ["Readiness"])

    def test_untranslated_volume_mount_is_omitted_but_reported(self):
        app = deployment()
        pod = app["spec"]["template"]["spec"]
        pod["volumes"] = [{"name": "scratch", "emptyDir": {}},
                          {"name": "data", "persistentVolumeClaim": {"claimName": "data"}}]
        pod["containers"][0]["volumeMounts"] = [
            {"name": "scratch", "mountPath": "/scratch"},
            {"name": "data", "mountPath": "/data"},
        ]
        result = convert([app])
        self.assertTrue(result.blocked)
        findings = [f for f in result.findings if f.code == "UNRESOLVED_VOLUME"]
        self.assertEqual(len(findings), 1)
        self.assertIn("data", findings[0].message)
        mounts = result.workloads[0]["properties"]["template"]["containers"][0]["volumeMounts"]
        self.assertEqual([mount["volumeName"] for mount in mounts], ["scratch"])

    def test_namespace_and_selector_join_not_first_service(self):
        app = deployment()
        other = deployment("api", "other")
        result = convert([service("api", "other"), service(), app, other])
        self.assertFalse(result.blocked)
        self.assertEqual([m["app"] for m in result.service_mapping], ["default-web", "other-api"])
        self.assertFalse(result.workloads[0]["properties"]["configuration"]["ingress"]["external"])
        self.assertEqual(result.workloads[0]["properties"]["template"]["scale"]["minReplicas"], 2)

    def test_configmap_envfrom_precedence_and_no_secret_payloads(self):
        app = deployment()
        container = app["spec"]["template"]["spec"]["containers"][0]
        container["envFrom"] = [{"configMapRef": {"name": "config"}}, {"secretRef": {"name": "creds"}}]
        container["env"] = [{"name": "MODE", "value": "explicit"},
                            {"name": "TOKEN", "valueFrom": {"secretKeyRef": {"name": "creds", "key": "TOKEN"}}}]
        config = {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": "config", "namespace": "default"},
                  "data": {"MODE": "default", "URL": "https://example.test"}}
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "creds", "namespace": "default"},
                  "data": {"TOKEN": "dG9wLXNlY3JldA=="}, "stringData": {"PASSWORD": "NEVER-EXPORT"}}
        result = convert([app, config, secret])
        env = {e["name"]: e for e in result.workloads[0]["properties"]["template"]["containers"][0]["env"]}
        self.assertEqual(env["MODE"]["value"], "explicit")
        self.assertIn("secretRef", env["TOKEN"])
        self.assertEqual(len(result.required_secrets), 2)
        output = json.dumps([result.report(), result.workloads])
        self.assertNotIn("NEVER-EXPORT", output)
        self.assertNotIn("dG9wLXNlY3JldA==", output)

    def test_missing_reference_blocks_but_optional_is_warning(self):
        for optional in (False, True):
            app = deployment()
            app["spec"]["template"]["spec"]["containers"][0]["env"] = [
                {"name": "MISSING", "valueFrom": {"configMapKeyRef": {
                    "name": "absent", "key": "x", "optional": optional}}}]
            result = convert([app])
            self.assertEqual(result.blocked, not optional)
            self.assertIn("MISSING_REFERENCE", [f.code for f in result.findings])

    def test_explicit_env_override_does_not_require_unused_secret(self):
        app = deployment()
        container = app["spec"]["template"]["spec"]["containers"][0]
        container["envFrom"] = [{"secretRef": {"name": "creds"}}]
        container["env"] = [{"name": "MODE", "value": "explicit"}]
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "creds", "namespace": "default"},
                  "stringData": {"MODE": "secret-but-overridden"}}
        result = convert([app, secret])
        self.assertEqual(result.required_secrets, {})
        self.assertEqual(result.workloads[0]["secretBindings"], [])

    def test_sidecars_init_probes_commands_and_emptydir(self):
        app = deployment()
        pod = app["spec"]["template"]["spec"]
        pod["containers"][0].update({
            "ports": [{"name": "health", "containerPort": 8080}],
            "startupProbe": {"httpGet": {"path": "/ready", "port": "health"}, "failureThreshold": 10},
            "command": ["nginx"], "args": ["-g", "daemon off;"],
            "volumeMounts": [{"name": "scratch", "mountPath": "/scratch"}]})
        pod["containers"].append({"name": "sidecar", "image": "busybox:1.37"})
        pod["initContainers"] = [{"name": "initialize", "image": "busybox:1.37"}]
        pod["volumes"] = [{"name": "scratch", "emptyDir": {}}]
        result = convert([app])
        template = result.workloads[0]["properties"]["template"]
        self.assertFalse(result.blocked)
        self.assertEqual(len(template["containers"]), 2)
        self.assertEqual(template["initContainers"][0]["name"], "initialize")
        self.assertEqual(template["containers"][0]["probes"][0],
                         {"type": "Startup", "failureThreshold": 10, "httpGet": {"path": "/ready", "port": 8080}})
        self.assertEqual(template["containers"][0]["volumeMounts"][0]["volumeName"], "scratch")
        self.assertEqual(template["volumes"][0]["storageType"], "EmptyDir")

    def test_memory_rounding_total_and_gpu_no_cpu_fallback(self):
        app = deployment()
        container = app["spec"]["template"]["spec"]["containers"][0]
        container["resources"] = {"limits": {"cpu": "100m", "memory": "700M"}}
        result = convert([app])
        self.assertEqual(result.workloads[0]["properties"]["template"]["containers"][0]["resources"],
                         {"cpu": .5, "memory": "1Gi"})
        self.assertIn("RESOURCE_ROUNDING", [f.code for f in result.findings])
        container["resources"] = {"requests": {"cpu": "100m", "memory": "128Mi"}}
        result = convert([app])
        self.assertIn("RESOURCE_ROUNDING", [f.code for f in result.findings])
        self.assertEqual(result.workloads[0]["properties"]["template"]["containers"][0]["resources"],
                         {"cpu": .25, "memory": "0.5Gi"})
        container["resources"] = {"limits": {"cpu": "100m", "memory": "700M"}}
        container["resources"]["limits"]["nvidia.com/gpu"] = 1
        self.assertTrue(convert([app]).blocked)
        container["resources"] = {"limits": {"cpu": 3, "memory": "6Gi"}}
        app["spec"]["template"]["spec"]["containers"].append(copy.deepcopy(container))
        app["spec"]["template"]["spec"]["containers"][1]["name"] = "sidecar"
        self.assertIn("POD_RESOURCE_TOTAL", [f.code for f in convert([app]).findings])

    def test_invalid_quantity_and_named_port_are_errors(self):
        app = deployment()
        app["spec"]["template"]["spec"]["containers"][0]["resources"]["requests"]["cpu"] = "-1"
        with self.assertRaises(InputError):
            convert([app])
        svc = service()
        svc["spec"]["ports"][0]["targetPort"] = "missing"
        with self.assertRaises(InputError):
            convert([deployment(), svc])

    def test_persistent_state_network_and_operators_block(self):
        result = convert(parse((ROOT / "examples" / "redesign.yaml").read_text()))
        codes = {f.code for f in result.findings if f.severity == "blocker"}
        self.assertTrue({"WORKLOAD_SEMANTICS", "VOLUME_REDESIGN", "NETWORK_ISOLATION", "CUSTOM_RESOURCE"} <= codes)
        self.assertFalse(result.report()["deploymentReady"])

    def test_ingress_does_not_make_backend_public(self):
        ingress = {"apiVersion": "networking.k8s.io/v1", "kind": "Ingress",
                   "metadata": {"name": "routes", "namespace": "default"}, "spec": {"rules": []}}
        result = convert([deployment(), service(), ingress])
        self.assertTrue(result.blocked)
        self.assertFalse(result.workloads[0]["properties"]["configuration"]["ingress"]["external"])
        self.assertIn("INGRESS_ROUTING", [f.code for f in result.findings])

    def test_shared_service_and_duplicate_container_names_are_not_accepted(self):
        first = deployment()
        second = deployment("second")
        second["spec"]["template"]["metadata"]["labels"]["app"] = "web"
        result = convert([first, second, service()])
        self.assertIn("SHARED_SERVICE", [f.code for f in result.findings])
        first["spec"]["template"]["spec"]["containers"] *= 2
        with self.assertRaises(InputError):
            convert([first])

    def test_https_backend_requires_explicit_tls_design(self):
        svc = service()
        svc["spec"]["ports"][0]["appProtocol"] = "https"
        result = convert([deployment(), svc])
        self.assertIn("BACKEND_TLS", [f.code for f in result.findings])

    def test_unknown_fields_hooks_and_security_context_are_not_silently_lost(self):
        app = deployment()
        app["metadata"]["annotations"] = {"helm.sh/hook": "pre-install"}
        app["spec"]["template"]["spec"]["hostNetwork"] = True
        app["spec"]["template"]["spec"]["containers"][0]["securityContext"] = {"privileged": True}
        result = convert([app])
        self.assertTrue(result.blocked)
        self.assertEqual(sum(f.code == "UNMAPPED_FIELD" for f in result.findings), 2)
        self.assertIn("ANNOTATION_REVIEW", [f.code for f in result.findings])

    def test_http_and_tcp_are_explicit_and_options_are_validated(self):
        svc = service()
        del svc["spec"]["ports"][0]["appProtocol"]
        result = convert([deployment(), svc])
        self.assertEqual(result.workloads[0]["properties"]["configuration"]["ingress"]["transport"], "tcp")
        result = convert([deployment(), svc], {"serviceTransports": {"default/web": "http2"}})
        self.assertEqual(result.workloads[0]["properties"]["configuration"]["ingress"]["transport"], "http2")
        with self.assertRaises(InputError):
            convert([deployment(), svc], {"serviceTransports": {"default/typo": "http"}})

    def test_cpu_hpa_mapping_and_custom_metric_blocking(self):
        hpa = {"apiVersion": "autoscaling/v2", "kind": "HorizontalPodAutoscaler",
               "metadata": {"name": "scale", "namespace": "default"}, "spec": {
                   "scaleTargetRef": {"apiVersion": "apps/v1", "kind": "Deployment", "name": "web"},
                   "minReplicas": 2, "maxReplicas": 20,
                   "metrics": [{"type": "Resource", "resource": {"name": "cpu",
                                "target": {"type": "Utilization", "averageUtilization": 70}}}]}}
        result = convert([deployment(), hpa])
        scale = result.workloads[0]["properties"]["template"]["scale"]
        self.assertFalse(result.blocked)
        self.assertEqual((scale["minReplicas"], scale["maxReplicas"]), (2, 20))
        self.assertEqual(scale["rules"][0]["custom"]["metadata"]["value"], "70")
        hpa["spec"]["metrics"] = [{"type": "External", "external": {"metric": {"name": "queue"}}}]
        self.assertIn("HPA_METRIC", [f.code for f in convert([deployment(), hpa]).findings])

    def test_jobs_preserve_triggers_and_reject_timezone_policy_drift(self):
        template = deployment()["spec"]["template"]
        template["spec"]["restartPolicy"] = "Never"
        job = {"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "once", "namespace": "default"},
               "spec": {"template": template, "backoffLimit": 2, "activeDeadlineSeconds": 120}}
        cron = {"apiVersion": "batch/v1", "kind": "CronJob", "metadata": {"name": "daily", "namespace": "default"},
                "spec": {"schedule": "0 0 * * *", "jobTemplate": {"spec": job["spec"]}}}
        result = convert([job, cron])
        self.assertFalse(result.blocked)
        self.assertEqual(result.workloads[0]["properties"]["configuration"]["triggerType"], "Manual")
        config = result.workloads[1]["properties"]["configuration"]
        self.assertEqual(config["replicaTimeout"], 120)
        self.assertEqual(config["scheduleTriggerConfig"]["cronExpression"], "0 0 * * *")
        cron["spec"]["timeZone"] = "America/Los_Angeles"
        cron["spec"]["concurrencyPolicy"] = "Forbid"
        self.assertTrue(convert([cron]).blocked)

    def test_secret_volume_externalized_and_missing_mount_blocks(self):
        app = deployment()
        pod = app["spec"]["template"]["spec"]
        pod["volumes"] = [{"name": "creds", "secret": {"secretName": "creds"}}]
        pod["containers"][0]["volumeMounts"] = [{"name": "creds", "mountPath": "/creds"}]
        sec = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "creds", "namespace": "default"},
               "stringData": {"token": "DO-NOT-EXPORT"}}
        result = convert([app, sec])
        self.assertFalse(result.blocked)
        self.assertEqual(result.workloads[0]["properties"]["template"]["volumes"][0]["storageType"], "Secret")
        self.assertNotIn("DO-NOT-EXPORT", json.dumps(result.workloads))
        pod["containers"][0]["volumeMounts"][0]["name"] = "absent"
        self.assertTrue(convert([app, sec]).blocked)

    def test_input_not_modified_and_output_is_deterministic(self):
        resources = [deployment(), service()]
        before = copy.deepcopy(resources)
        first = convert(resources)
        second = convert(resources)
        self.assertEqual(first.report(), second.report())
        self.assertEqual(first.workloads, second.workloads)
        self.assertEqual(resources, before)


if __name__ == "__main__":
    unittest.main()
