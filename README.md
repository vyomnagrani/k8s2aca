# k8s2aca

**Turn Helm charts or Kubernetes manifests into a reviewable Azure Container Apps migration bundle.**
Use the CLI directly, or use the included Copilot skill to assess gaps and work through architecture decisions.
Both paths use the same deterministic conversion engine. No AI subscription or Azure account is needed to convert.

**Status: early release, not a universal or production-certified migrator.** Supported mappings are automated;
unsupported behavior is reported as a blocker, not silently discarded. A successful conversion is not proof of
application compatibility. Review, Azure validation and workload testing are required before customer production use.

## Quick start

Requires Python 3.10+. Helm 3+ is needed only for chart inputs; Azure CLI/Bicep only for deployment validation.

```powershell
git clone https://github.com/vyomnagrani/k8s2aca.git
cd k8s2aca
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
python -m k8s2aca convert --manifests examples\hello.yaml --output out\hello
```

On macOS/Linux, activate the virtual environment with `source .venv/bin/activate` and use native path separators.
`k8s2aca` and `python -m k8s2aca` are equivalent. Nothing is published to PyPI by this repository.

### Give it a Helm chart

```powershell
python -m k8s2aca assess --chart .\examples\chart --release shop --namespace demo --output out\assessment
python -m k8s2aca convert --chart .\examples\chart --release shop --namespace demo --set-string "configuration.greeting=Hello customer" --output out\shop
```

For your own chart:

```powershell
python -m k8s2aca convert --chart .\my-chart --values .\values-prod.yaml --release myapp --namespace production --output out\production
```

`--values` and `--set-string` are repeatable. Local chart directories, packaged chart archives and Helm/OCI
references accepted by `helm template` can be used. Pin remote versions with `--chart-version`; prefer local
vendored charts for reproducibility.
Resolve dependencies yourself using `helm dependency build` after reviewing the chart and its lock file.
The tool never installs releases, runs hooks, downloads dependencies automatically, or reads your cluster.
It renders with `helm template --include-crds`, so CRDs and hook resources are assessed too.
Use `--kube-version` and repeatable `--api-version` for capability-dependent templates.
Helm `lookup` does not query a cluster in this workflow; charts relying on it need an explicit migration review.

### Give it manifests or a cluster export

```powershell
python -m k8s2aca convert --manifests .\rendered-manifests --namespace production --output out\manifests
```

Files, directories (recursively), multi-document YAML, JSON, arrays and Kubernetes `List` exports are supported.
Only give `--manifests` a directory containing rendered resources, not values files, templates or previous outputs.
Explicit resource namespaces are preserved; `--namespace` fills missing namespaces.

For a live cluster, first export only the selected application namespace with your normal read-only Kubernetes
credentials. Include referenced ConfigMaps, Secrets, Services, HPAs and relevant ingress/network/storage policies.
Do not export system namespaces. Secret exports are sensitive even though this tool excludes Secret payloads from outputs.
See [deployment and cutover](docs/DEPLOYMENT.md) for a review checklist.

## What you get

```text
out/shop/
  assessment.json       machine-readable inventory, mappings, findings, required secret keys
  assessment.md         human-readable actions
  README.md             bundle instructions
  aca/*.yaml            one ACA resource review skeleton per workload
  infra/main.bicep      environment + logging + all apps/jobs
  infra/modules/*       per-workload Bicep and normalized model
```

If there are blockers, **all infrastructure and YAML move under `draft/`**. There is deliberately no deployment
template at the normal path. Resolve blockers in a migration copy of your input and reconvert into a new directory.
`assess` emits only the assessment, without deployment artifacts. Existing output directories are never overwritten.

Bicep is the canonical deployment path: it provisions a Consumption workload-profile environment, Log Analytics,
multiple Container Apps/Jobs and system-assigned identities. It requires `migrationReviewed=true`.
It does **not** create permissions for identities or assume that a missing Azure dependency works.
ACA YAML is a review skeleton: Bicep binds the environment and secure secret values; don't feed these files to
`az deployment group create` as ARM templates.
Blocked drafts omit mounts whose volumes cannot be translated and probes outside the selected ACA API range;
the assessment identifies each omission. These drafts are incomplete design aids, not deployable equivalents.

Exit codes: **0** = bundle written with no static blockers (still needs review); **1** = input/tool/I/O error;
**2** = assessment written with blockers, or warnings when `--strict` is supplied
(invalid CLI syntax also uses argparse's exit code 2, without writing an assessment).
`assessment.json` always reports `deploymentReady: false`: static conversion cannot certify deployment readiness.

## Mappings and limits

| Kubernetes input | Generated target / decision |
| --- | --- |
| Deployment, ReplicaSet, Pod | One ACA app per workload; preserve sidecars together, commands, arguments and init containers |
| CPU and memory | Round up to Consumption-compatible CPU/memory pairs; check total pod allocations; block oversized/GPU/extended resources |
| Service | Match pod labels **within the namespace**; map a single TCP/HTTP port; resolve named ports; internal by default |
| ConfigMap environment values | Resolve `envFrom`/`configMapKeyRef` at conversion time; explicit `env` overrides `envFrom` |
| Secret environment values / volumes | Emit secret references and secure parameter bindings; **never export Secret payloads** |
| HTTP/TCP probes | Preserve startup/readiness/liveness and supported timings; block unsupported handlers/ranges |
| `emptyDir: {}` | Replica-scoped ACA EmptyDir |
| Job / CronJob | ACA Manual / Schedule Jobs; UTC schedules, retries, timeout, parallelism and completion checks |
| HPA CPU/memory utilization | ACA/KEDA resource rules; warn about the changed utilization baseline |
| Ingress / custom controllers | Block for explicit routing/TLS design; ACA ingress, Front Door/WAF or API Management as appropriate |
| ConfigMap files / PVC / CSI / hostPath | Block for file/storage redesign; App Configuration is **not** a transparent mounted-file replacement |
| StatefulSet / DaemonSet | Draft only; stable pod identity, ordered stateful rollout and node-local scheduling are not ACA features |
| CRDs / operators / custom resources | Identify the controller and replace its behavior with reviewed Azure services/IaC, or retain it on AKS |
| NetworkPolicy / RBAC / service accounts | Explicit isolation and managed-identity redesign; APIM/Front Door do not replace east-west pod policy |
| Unknown resources, fields, behavioral annotations / Helm hooks | Block for review instead of claiming a complete migration |

This release **recommends but does not automatically provision** Front Door, APIM, App Configuration, Key Vault,
Azure Files or managed databases. Those choices require application, networking, data and security decisions.
The Copilot skill guides these extensions; generated bespoke infrastructure must be independently reviewed.
See [mapping decisions](docs/MAPPINGS.md) for details and official references.

Kubernetes Service DNS names and service-port aliases do not carry over. The report lists each Service's target
ACA app and port; update clients and test connectivity. A Service without `appProtocol` defaults conservatively to
TCP, not guessed HTTP. Set transport explicitly with `--options examples\options.json` (keys are `namespace/service`).
External TCP, multiple selecting Services, headless Services and multiple Service ports require a reviewed design.

## Use with GitHub Copilot

The repository includes [.github/skills/k8s2aca/SKILL.md](.github/skills/k8s2aca/SKILL.md).
In a Copilot client supporting repository skills, open this checkout and ask:

> Use the k8s2aca skill to migrate my Helm chart. Assess first, show blockers, then generate a migration bundle.

To use it in another repository, copy the **whole** `.github\skills\k8s2aca` directory into that repository's
`.github\skills` directory. Install this CLI in the Python environment that Copilot uses, from a reviewed checkout
or a pinned Git commit. Skill discovery/enabling depends on your Copilot client.
No Goose, Foundry project, cloud model deployment or separate conversion implementation is required.

## Safety and contribution

All conversion runs locally. Only explicit remote chart references/values URLs cause Helm network access.
No telemetry, cluster mutation, automatic Azure deployment, or automatic database/data migration is performed.
Only use trusted charts and values; Helm is a separate executable. YAML aliases and duplicate keys are rejected;
input is limited to 16 MiB and 5,000 resources. Helm runs with a 120-second timeout.
Source values must be JSON-compatible; quote dates and reject nonfinite numbers/custom YAML types.

Secret resource payloads are omitted, but ordinary environment literals, arguments and ConfigMap values are copied.
**Do not put credentials in these fields or commit customer inputs/output bundles.** Do not pass real secrets
through `--set-string` (shell history/process listings). Review artifacts before sharing them.

Development:

```powershell
python -m pip install -e .
python -m unittest discover -s tests -v
```

Helm integration tests run when `helm` is on PATH. Set `BICEP_CLI` to a Bicep executable to also compile generated
app/job/secret bundles. CI enables both. Cloud deployment and customer workload behavior are not tested by CI.

The [repository history and consolidation notes](docs/HISTORY.md) explain the previous contributors' paths.
MIT licensed; see [LICENSE](LICENSE).
