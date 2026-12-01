---
name: k8s2aca
description: Assess Helm charts or Kubernetes manifests for migration to Azure Container Apps; generate ACA YAML, Bicep and actionable migration findings using the shared k8s2aca CLI.
license: MIT
---

# Kubernetes / Helm to Azure Container Apps

Use the installed `k8s2aca` CLI (`python -m k8s2aca`) as the conversion engine. Never invent a second
manifest-to-ACA implementation or describe an unsupported Kubernetes feature as automatically migrated.
This skill is for the user's migration workflow, not deployment of a hosted AI agent.

## 1. Establish the source and acceptance criteria

Identify the chart/manifests, values, release, namespaces and target application boundary. Confirm whether
cluster discovery is permitted; otherwise work only from supplied files. Ask for endpoints, authentication,
data/storage, private networking, availability and cutover/rollback expectations that cannot be inferred.
Do not ask for credentials or put secrets in prompts, command arguments, output logs or Git.

Confirm `python -m k8s2aca --version`. If absent, install from the user's reviewed checkout/pinned source
in the intended environment; never assume a similarly named public package is the official tool.
For charts, verify Helm availability. Do not automatically install releases or run chart hooks.
Only use trusted charts/values and explicitly approved remote references.

## 2. Assess first

Run `python -m k8s2aca assess --chart <chart> --values <values> --release <release> --namespace <namespace> --output <new-output>`,
or use `--manifests <file-or-directory>`. Read `assessment.json` and `assessment.md`.
Exit code 2 means findings were written, not a tool crash; code 1 means an input/tool/I/O error.
Keep customer exports, values and output bundles private and out of Git.

Explain the proposed workload boundaries and **every blocker**. Classify decisions as automatically mapped,
needs an explicit architecture/application change, or must remain on AKS. Never silently omit a dependency.
Do not remove source controls just to get a green report. Preserve original inputs and work in a migration copy.

## 3. Resolve semantic gaps with the user

- ConfigMap env values are static resolution. App Configuration requires SDK/provider/refresh integration;
  it does not transparently replace mounted files. Use image/init-container materialization where appropriate.
- Externalize secrets through secure parameters or Key Vault references with explicit managed identity/RBAC.
  Never paste original Kubernetes Secret payloads into generated files.
- Keep sidecars/init containers with their pod. StatefulSets, node agents, privileged containers and custom
  controllers are not automatically compatible with ACA.
- For CRDs/operators, identify the reconciled data plane. Choose reviewed managed Azure services/Bicep,
  or retain the controller/dependency on AKS with a documented hybrid boundary.
- Use ACA ingress for simple endpoints, Front Door/WAF for global host/path routing, or API Management for
  API policies. Preserve TLS/auth/rewrite/origin restrictions. These are not NetworkPolicy replacements.
- Explicitly design isolation with environments/VNet controls, registry access, workload identities,
  storage/data migration, Service DNS/port changes and scaling behavior.

Consult current official Azure documentation before authoring supplementary Bicep or changing an application.
Record the decisions and required implementation in the user's requested migration deliverables.
Do not claim the CLI provisions adjunct services that it only recommends.

## 4. Generate and verify

Run `convert` with the reviewed inputs into a **new** output directory. Review the assessments again.
Artifacts under `draft/` remain blocked; they are not deployable equivalents. Bicep is the canonical deployment
path; per-resource ACA YAML is a review skeleton with no secret values or environment binding.

Compile generated and supplementary Bicep; after selecting Azure context with the user, run Azure validation
and what-if. Do not deploy, start jobs, change DNS, copy data, or remove Kubernetes resources without explicit
approval. Production use requires workload-specific behavior, security, connectivity, scaling, failure recovery
and rollback testing. A successful static conversion is not a successful migration.

## CLI reference

- `assess|convert --chart <chart>` or `--manifests <path>`; `--output <new-directory>` is required.
- Helm: pin remote charts with `--chart-version`; repeat `--values` / `--set-string`;
  use `--kube-version` / repeat `--api-version` when needed.
- `--options <json>` supports `serviceTransports` keyed by `namespace/service` with `http`, `http2` or `tcp`.
- `--strict` returns 2 for warnings too. No command automatically deploys.
