"""Bounded local manifest ingestion and Helm rendering (never installs a release)."""

import json
import subprocess
from pathlib import Path
from typing import Any

import yaml
from yaml.events import AliasEvent

MAX_BYTES = 16 * 1024 * 1024
MAX_RESOURCES = 5000
Resource = dict[str, Any]


class InputError(ValueError):
    """An input cannot be safely interpreted."""


class ManifestLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(AliasEvent):
            raise InputError("YAML aliases are not supported; expand anchors before conversion.")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if any(not isinstance(key, str) for key in keys):
            raise InputError("YAML mapping keys must be strings.")
        if len(set(keys)) != len(keys):
            raise InputError("Duplicate YAML keys are ambiguous; remove duplicates.")
        return super().construct_mapping(node, deep=deep)


def parse(text: str, namespace: str = "default") -> list[Resource]:
    if len(text.encode("utf-8")) > MAX_BYTES:
        raise InputError("Input exceeds the 16 MiB limit.")
    resources: list[Resource] = []

    def collect(value):
        if value is None:
            return
        if isinstance(value, list):
            for item in value:
                collect(item)
            return
        if not isinstance(value, dict):
            raise InputError("Each document must be a Kubernetes object or list.")
        if value.get("kind") == "List":
            if not isinstance(value.get("items"), list):
                raise InputError("Kubernetes List.items must be an array.")
            collect(value["items"])
            return
        meta = value.get("metadata")
        if not isinstance(meta, dict) or not isinstance(meta.get("name"), str):
            raise InputError("Every resource needs metadata.name; generateName is not supported.")
        if not all(isinstance(value.get(key), str) for key in ("apiVersion", "kind")):
            raise InputError("Every resource needs apiVersion and kind.")
        meta.setdefault("namespace", namespace)
        if not isinstance(meta["namespace"], str) or not meta["name"] or not meta["namespace"]:
            raise InputError("Resource names and namespaces must be nonempty strings.")
        resources.append(value)
        if len(resources) > MAX_RESOURCES:
            raise InputError("Input exceeds the 5000 resource limit.")

    try:
        for document in yaml.load_all(text, Loader=ManifestLoader):
            collect(document)
    except InputError:
        raise
    except yaml.YAMLError as exc:
        # Parser exceptions include source snippets, which can contain secrets.
        raise InputError("Invalid YAML; check syntax locally (source values are not logged).") from exc
    except RecursionError as exc:
        raise InputError("Input nesting is too deep.") from exc
    except ValueError as exc:
        raise InputError("YAML contains an invalid scalar value.") from exc
    if not resources:
        raise InputError("No Kubernetes resources found.")
    try:
        json.dumps(resources, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise InputError("Kubernetes values must be JSON-compatible; quote dates and remove nonfinite numbers/custom YAML types.") from exc
    seen = set()
    for resource in resources:
        meta = resource["metadata"]
        identity = (resource["apiVersion"].split("/")[0] if "/" in resource["apiVersion"] else "",
                    resource["kind"], meta["namespace"], meta["name"])
        if identity in seen:
            raise InputError(f"Duplicate resource: {resource['kind']} {meta['namespace']}/{meta['name']}.")
        seen.add(identity)
    return resources


def read_manifests(path: Path, namespace: str) -> list[Resource]:
    if path.is_dir() and (path / "Chart.yaml").exists():
        raise InputError("This is a Helm chart. Use --chart instead of a manifest path.")
    files = sorted(p for p in path.rglob("*") if p.suffix.lower() in {".yaml", ".yml", ".json"}) if path.is_dir() else [path]
    if not files:
        raise InputError("No YAML or JSON files found.")
    if sum(p.stat().st_size for p in files) > MAX_BYTES:
        raise InputError("Combined input exceeds the 16 MiB limit.")
    return parse("\n---\n".join(p.read_text(encoding="utf-8-sig") for p in files), namespace)


def render_chart(chart: str, values: list[str], settings: list[str],
                 release: str, namespace: str, kube_version: str | None,
                 api_versions: list[str], chart_version: str | None = None) -> str:
    command = ["helm", "template", release, chart, "--namespace", namespace, "--include-crds"]
    for value in values:
        command.extend(["--values", value])
    for setting in settings:
        command.extend(["--set-string", setting])
    if kube_version:
        command.extend(["--kube-version", kube_version])
    if chart_version:
        command.extend(["--version", chart_version])
    for version in api_versions:
        command.extend(["--api-versions", version])
    try:
        result = subprocess.run(command, capture_output=True, timeout=120, check=False)
    except FileNotFoundError as exc:
        raise InputError("Helm is required for --chart. Install Helm 3+ or supply rendered YAML.") from exc
    except subprocess.TimeoutExpired as exc:
        raise InputError("Helm rendering timed out after 120 seconds.") from exc
    if result.returncode:
        raise InputError("helm template failed. Run it locally to inspect errors; stderr is withheld to protect values.")
    if len(result.stdout) > MAX_BYTES:
        raise InputError("Rendered Helm output exceeds the 16 MiB limit.")
    try:
        return result.stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InputError("Helm output must be UTF-8.") from exc


def read_options(path: Path | None) -> Resource:
    if path is None:
        return {}
    try:
        options = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise InputError("Options must be a JSON object; see examples/options.json.") from exc
    if not isinstance(options, dict) or set(options) - {"serviceTransports"}:
        raise InputError("Options supports only serviceTransports.")
    transports = options.get("serviceTransports", {})
    if not isinstance(transports, dict) or any(
        not isinstance(key, str) or value not in ("http", "http2", "tcp")
        for key, value in transports.items()
    ):
        raise InputError("serviceTransports must map namespace/service names to http, http2, or tcp.")
    return options
