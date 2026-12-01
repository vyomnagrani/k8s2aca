"""Write isolated review bundles; never overwrite existing customer files."""

import json
import tempfile
from importlib.resources import files
from pathlib import Path

import yaml

from .engine import Assessment
from .inputs import InputError


def json_file(path: Path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True) + "\n", encoding="utf-8")


def report_markdown(result: Assessment) -> str:
    report = result.report()
    lines = ["# Migration assessment", "", f"Status: **{report['status']}**. Human review is always required.",
             "", f"Workloads: {len(result.workloads)}; blockers: {report['summary']['blocker']}; "
             f"warnings: {report['summary']['warning']}.", "",
             "Secret payloads are excluded. Plain environment variables and ConfigMap values are not redacted: "
             "treat this bundle as customer-confidential.", "",
             "## Findings", ""]
    for finding in result.findings:
        lines.extend([f"### {finding.severity.upper()}: {finding.code}", "",
                      f"Resource: `{finding.resource}`", "", finding.message, "",
                      f"Action: {finding.action}", ""])
    if not result.findings:
        lines.extend(["No static mapping findings. This is not a runtime or Azure deployment certification.", ""])
    lines.extend(["## Required secret bindings", "",
                  "Provide these keys in the secure `secretValues` Bicep object; no values are exported.", ""])
    for token, source in sorted(result.required_secrets.items()):
        lines.append(f"- `{token}`: Secret `{source['namespace']}/{source['secret']}`, key `{source['key']}`")
    return "\n".join(lines) + "\n"


def infrastructure(root: Path, result: Assessment):
    root.mkdir()
    modules = root / "modules"
    modules.mkdir()
    main = files("k8s2aca").joinpath("templates", "environment.bicep").read_text(encoding="utf-8")
    for index, workload in enumerate(result.workloads):
        basename = workload["name"]
        json_file(modules / f"{basename}.json", workload)
        template = files("k8s2aca").joinpath("templates", "workload.bicep").read_text(encoding="utf-8")
        template = template.replace("__MODEL__", basename + ".json").replace("__TYPE__", workload["type"])
        (modules / f"{basename}.bicep").write_text(template, encoding="utf-8")
        main += f"""
module workload{index} './modules/{basename}.bicep' = {{
  name: '{basename}'
  params: {{
    location: location
    environmentId: environment.id
    secretValues: secretValues
  }}
}}
"""
    (root / "main.bicep").write_text(main, encoding="utf-8")


def write_bundle(destination: Path, result: Assessment, assess_only: bool = False):
    if destination.exists():
        raise InputError("Output already exists. Choose a new --output directory; existing files are never overwritten.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".k8s2aca-", dir=destination.parent) as temp:
        bundle = Path(temp) / "bundle"
        bundle.mkdir()
        json_file(bundle / "assessment.json", result.report())
        (bundle / "assessment.md").write_text(report_markdown(result), encoding="utf-8")
        if not assess_only:
            target = bundle / "draft" if result.blocked else bundle
            target.mkdir(exist_ok=True)
            aca = target / "aca"
            aca.mkdir()
            for workload in result.workloads:
                # Secret-bearing workloads use Bicep to bind values. YAML is a review skeleton.
                value = {"name": workload["name"], "type": workload["type"],
                         "properties": workload["properties"]}
                (aca / f"{workload['name']}.yaml").write_text(
                    yaml.safe_dump(value, sort_keys=False), encoding="utf-8")
            infrastructure(target / "infra", result)
            instructions = (
                "# Review bundle\n\n"
                "Start with assessment.md. This tool does not deploy or execute jobs.\n\n"
                + ("BLOCKED: all artifacts in draft/ are incomplete design aids, not deployable equivalents. "
                   "Resolve blockers in a migration copy of the input and reconvert.\n\n" if result.blocked else
                   "No static blockers were found. Review warnings, service DNS/ports, exposure, sizing, "
                   "image architecture/registry access and application behavior before deployment.\n\n")
                + "ACA YAML is a per-resource review skeleton, not an ARM template. "
                "Use the Bicep bundle to create the environment, bind secrets, and deploy workloads.\n"
            )
            (bundle / "README.md").write_text(instructions, encoding="utf-8")
        bundle.rename(destination)
