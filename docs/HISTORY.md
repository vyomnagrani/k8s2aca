# Repository history and consolidation

The local checkout originally stopped at `bed6f24` (July 25, 2025).
On reconciliation, `origin/main` was at `3bd0596` (March 11, 2026), 17 commits ahead with no local-only
commits or uncommitted changes. A fast-forward preserved all remote contribution history.

The previous repository explored several paths:

| Contribution | What it added | Consolidation |
| --- | --- | --- |
| Initial converter; [PR #1](https://github.com/vyomnagrani/k8s2aca/pull/1) | Python manifest conversion and generated example fixes | Replaced by a packaged, shared deterministic engine and regression fixtures |
| [PR #2](https://github.com/vyomnagrani/k8s2aca/pull/2) | Flask upload/download UI, deployment scripts/workflow | Removed in favor of the approved CLI + skill; no duplicate web conversion path |
| [PR #3](https://github.com/vyomnagrani/k8s2aca/pull/3) | Moved converter, Goose migration agent, templates, cluster exports, demo application | Removed prototypes and captured workspaces; preserve examples as small synthetic fixtures instead |
| `3bd0596` | Broad Azure cloud migration skill/reference contribution | Replaced by focused `k8s2aca` Copilot skill using the same tested engine |

The old converter could flatten multi-workload input and use the first Service without a namespace/selector
join. Output also mixed Kubernetes fields with ACA schema conventions, and Secret values could be treated as
ordinary env values. The new engine resolves joins explicitly, externalizes Secret bindings, compiles generated
Bicep in CI and distinguishes unresolved semantics from successful mappings.

Legacy paths (`convert-app`, `agent`, `migrate-app`, `azure-skills-contribution`, root `templates` and
deployment `scripts`) are retired, not supported compatibility interfaces. Find their originals in Git history
at `3bd0596`. No history rewriting or remote branch deletion is needed. The old push-triggered cloud deployment
workflow is replaced by local/offline CI validation so contributions cannot unexpectedly provision resources.

This cleanup does not remove previously published exports from Git history, invalidate any credentials, or
delete previously deployed Azure resources. Review prior public artifacts separately if exposure is a concern.
