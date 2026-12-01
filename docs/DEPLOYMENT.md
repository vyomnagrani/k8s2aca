# Review, validation and cutover

Conversion makes no Azure changes. Never deploy a `draft/` bundle as if it were an equivalent migration.
This checklist is for a bundle with no static blockers, after reviewing every warning.

## 1. Capture the source contract

Record the chart version/digest, values, namespace, Kubernetes version and rendered resources in a private location.
Pin images by digest and confirm Linux/amd64 support. Include dependent resources and operator ownership information.
`helm template` is offline rendering, not discovery: `lookup`, runtime-injected sidecars, admission policies,
external secrets and cluster defaults may not appear in chart output. Include relevant live resources deliberately.

For a chosen application namespace, an optional export using your existing read-only kubectl context is:

```powershell
kubectl get deployments,replicasets,pods,services,configmaps,secrets,ingresses,networkpolicies,hpa,statefulsets,daemonsets,jobs,cronjobs,pvc,serviceaccounts,roles,rolebindings,poddisruptionbudgets -n my-namespace -o yaml > application-export.yaml
```

Before conversion, select the desired workload controllers: a live Deployment export can also include its
owned ReplicaSets and Pods. Do not convert all three into duplicate apps. Remove completed historical Jobs
and stale revisions from a migration copy. This command does not export cluster-scoped CRDs, custom resources,
mutating webhooks, cluster RBAC, PVs or external dependencies: inventory those separately.
Never commit the export; it contains Secret values. Conversion intentionally does not copy Secret payloads.

For every endpoint document DNS, port, TLS, paths, authentication, retries and caller dependencies. Capture success,
failure, background-processing and scheduled-job behavior before changing infrastructure.

## 2. Review the generated assessment

- Resolve all blockers in a migration copy of the input; rerun into a new directory.
- Treat namespaces as naming only, not isolation. Use separate environments where required.
- Verify public ingress is intentional. Internal app ingress does not implement NetworkPolicy.
- Review resource rounding, cost, HPA utilization, minimum replicas and CPU/memory totals.
- Preserve pod sidecars together; verify init-container startup ordering and shared files.
- Assign managed identity roles and private registry access explicitly. Verify each image can be pulled.
- Update Service DNS/ports and environment references; Kubernetes DNS is not available in ACA.
- Design certificates, DNS, edge/API routing, private networking, data migration and recovery as necessary.

Do not remove source controls just to make the assessment pass. Record why a behavior is obsolete or how its
equivalent is implemented, reviewed and tested. If an operator or cluster-level requirement cannot be replaced,
keep that component on AKS and migrate only an independently runnable boundary.

## 3. Validate infrastructure

Use your explicitly selected subscription and region; the tool never chooses an Azure subscription.
Install Azure CLI and Bicep, authenticate, then select the intended subscription:

```powershell
az login
az account set --subscription "<subscription-id>"
az bicep build --file out\shop\infra\main.bicep
az group create --name "<resource-group>" --location "<region>"
az deployment group validate --resource-group "<resource-group>" --template-file out\shop\infra\main.bicep --parameters migrationReviewed=true
az deployment group what-if --resource-group "<resource-group>" --template-file out\shop\infra\main.bicep --parameters migrationReviewed=true
```

For workloads with secrets, the secure `secretValues` object must contain **all** tokens listed in
`assessment.json.requiredSecrets`. Supply it through a protected deployment pipeline or an access-restricted,
git-ignored ARM parameter file (`--parameters @<private-parameters-file>`). Do not use real secret values on a
command line. No fake secret defaults are generated; missing keys fail validation/deployment.

For production, prefer Key Vault references with managed identity and least-privilege secret access. Change
the workload secret bindings to `keyVaultUrl` + `identity`, provision/reuse the vault, and assign access before
deployment. The converter does not claim that assigning an identity automatically grants permissions.

The Bicep creates an external-capable Consumption-profile environment with default networking and a Log Analytics
workspace (30-day retention, 1 GiB daily cap). Review log cost and cap-related observability gaps. It is not a
private enterprise landing zone: extend networking/policies before deployment where required. `what-if` is not
a quota, region availability, image compatibility or runtime acceptance check.

## 4. Deploy only after approval

The following command creates billable Azure resources. Run only after approving the assessment, cost,
security and what-if results:

```powershell
az deployment group create --resource-group "<resource-group>" --template-file out\shop\infra\main.bicep --parameters migrationReviewed=true
```

Include protected secret parameters if required. Jobs are not started by creating a Manual Job definition.
ACA Schedule Jobs can begin executing once provisioned: review schedule, idempotency, retries and duplicate
execution risks before deploying. Avoid simultaneously active source/target schedulers during cutover.

## 5. Verify behavior and cut over

Run workload-specific acceptance tests in a nonproduction environment. Check internal and external reachability,
authentication/authorization, health probes, cold starts, scale-out/in, sidecars, file mounts, secret rotation,
job outcomes, retries, observability and failure recovery. Load-test and compare behavior to the source baseline.

Migrate persistent data with the selected service's supported tooling and an explicit consistency/downtime plan;
this tool never copies volumes or databases. Keep the Kubernetes deployment and data recovery path available.
Shift DNS/traffic gradually only after acceptance. Define rollback signals and test rollback before deleting
source resources. Cleanup is a separate, explicitly approved operation.
