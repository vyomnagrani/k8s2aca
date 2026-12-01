# Mapping decisions

The engine is intentionally deterministic. The assessment records each input identity, generated workload,
Service mapping, finding and required secret token. Findings are `info`, `warning` or `blocker`, each with an
action. `schemaVersion` is `1.0`. All results require review; no static result certifies production readiness.

## Workloads and compute

Deployments, ReplicaSets and Pods become apps; each pod's regular containers remain together. Init containers
remain init containers. Requests and limits have different semantics in Kubernetes and ACA: the engine takes
the larger CPU/memory requirement and rounds upward to a supported Consumption ratio (0.25 vCPU : 0.5 GiB).
The generated workload-profile environment supports up to 4 vCPU / 8 GiB per replica. Container and conservative
combined regular/init totals are checked. Larger/GPU allocations are blockers, not a fictional Dedicated profile.

CPU/memory HPA Utilization metrics become KEDA CPU/memory rules. Rounded target allocations change the denominator;
load-test thresholds. Absolute/custom/external metrics and HPA behavior policies require explicit rules.
Rollout strategy and scheduling/security fields are not dropped silently. Kubernetes availability/identity
semantics such as StatefulSets, DaemonSets, security contexts and disruption budgets require a design review.
Do not assume an app's namespace prefix implements multi-tenant isolation.

Jobs become Manual Jobs; CronJobs become UTC Schedule Jobs. Replica timeout, retries and matching
parallelism/completion counts are carried over. Kubernetes total completions, indexed jobs, suspension,
concurrency locking, time zones and lifecycle/history policies are not assumed equivalent.
The engine emits warnings for job retention/retry/startup review and blockers for unsupported execution semantics.

## Networking

Service selectors are joined to pod-template labels in the same namespace, not to the first Deployment.
Named target ports must resolve uniquely. HTTP must be declared with `appProtocol` or `serviceTransports` options;
otherwise TCP is chosen with a warning. A worker without a Service has no ingress inferred from container ports.
LoadBalancer/NodePort requests produce explicit exposure warnings; public TCP needs additional design.
Headless/multi-port Services and multiple selecting Services block the generic conversion.

Service DNS, aliases and service ports are not recreated. Clients must use ACA service discovery/endpoints,
and integration tests must prove that protocols and addressing still work.

Ingress routes are not flattened into a public backend: doing that can bypass authentication, WAF, rewrite
rules, TLS and path restrictions. For each Ingress/controller, select:

| Requirement | Candidate target | Must be designed |
| --- | --- | --- |
| Simple single-app HTTP | ACA ingress | Certificate/DNS, target port, exposure, authentication |
| Global host/path routing, WAF | Azure Front Door | Origins, routes, certificates, private link/origin restrictions, WAF policy, cost |
| API auth, quotas, transformations | API Management | API operations, policies, backend identity, networking, SKU/cost |
| Pod network policy | Separate ACA environments/VNet controls, or retain AKS | East-west isolation and egress; neither Front Door nor APIM is a replacement |

These are recommendations, not automatically provisioned adjunct services. The same applies to newer ACA
routing capabilities: validate feature availability/API versions and behavior before choosing them.

## Configuration and secrets

`envFrom` sources merge in order; explicit `env` wins. ConfigMap values must be strings. Optional missing
references are warnings; required missing resources/keys block conversion. Kubernetes variable expansion
and `.svc` DNS references in visible env/arguments block automatic conversion. This heuristic does not discover
endpoints embedded in application binaries, opaque files or secret payloads: runtime review is required.

Secret data/stringData is used only to discover key names; values are never exported, decoded or logged.
Tokenized names reference required secure Bicep parameter values. Secret volumes map to ACA Secret volumes.
Default modes, optional volumes and per-mount read-only flags require review rather than silently changing
file permissions or startup behavior. Registry credentials are not copied.

ConfigMaps used as environment variables need no extra Azure service. For dynamic configuration,
App Configuration requires SDK/provider integration, identity/RBAC and a refresh strategy. A store does not
magically supply mounted files. ConfigMap files need image/init-container materialization or application
changes. PVCs/CSI/hostPath need Azure Files/managed storage or a managed database, with a data migration plan.
`emptyDir: {}` maps to replica-scoped EmptyDir; medium/size constraints require review.
When a volume cannot be translated, its mounts are omitted from the blocked draft and identified in the
assessment. Probes with timings outside the selected ACA API range are likewise omitted and blocked rather
than silently clamped; redesign and test their startup and failure budgets before deployment.

## Operators and other resources

CRDs describe an API; custom resources generally depend on a continuously running controller. Neither can
be translated by renaming fields. Identify what the operator actually provisions and reconciles:

1. Use a managed Azure service if it preserves the application's required contract (for example, a managed
   PostgreSQL service), with reviewed Bicep, connectivity, identity, data migration and recovery procedures.
2. Keep the controller/dependency on AKS if it relies on the Kubernetes API, privileged access, node identity,
   an unsupported protocol, or reconciliation semantics without a safe managed replacement.
3. Migrate only the independent app boundary and explicitly document the hybrid dependency.

Helm hooks are not executed. Behavioral annotations (mesh injection, controller policies, checksums and hooks)
block conversion. Metadata export/status fields are not runtime configuration and are not emitted.
Unknown workload/pod/container fields block generic conversion so additions do not silently disappear.
The input is not a full Kubernetes OpenAPI validator: validate source manifests independently too.

## Official target references

- [Container configuration and Consumption allocations](https://learn.microsoft.com/azure/container-apps/containers)
- [Container Apps Bicep/ARM API 2025-01-01](https://learn.microsoft.com/azure/templates/microsoft.app/2025-01-01/containerapps)
- [Jobs Bicep/ARM API 2025-01-01](https://learn.microsoft.com/azure/templates/microsoft.app/2025-01-01/jobs)
- [ACA ingress](https://learn.microsoft.com/azure/container-apps/ingress-overview)
- [Storage mounts](https://learn.microsoft.com/azure/container-apps/storage-mounts)
- [Secrets and Key Vault references](https://learn.microsoft.com/azure/container-apps/manage-secrets)
- [Scaling rules](https://learn.microsoft.com/azure/container-apps/scale-app)
- [App Configuration integration](https://learn.microsoft.com/azure/azure-app-configuration/overview)
- [Front Door architecture](https://learn.microsoft.com/azure/frontdoor/front-door-overview)
- [API Management concepts](https://learn.microsoft.com/azure/api-management/api-management-key-concepts)

The public [AWS k8s2ecs conversion description](https://awslabs.github.io/specctl/k8s2ecs/) informed the
resource-by-resource scope and review workflow. This is an independent ACA implementation, not a port or a claim
of feature parity. New mappings require representative fixtures, regression tests and target schema validation.
