# Source permissions

A reviewed trace remains linked to the environments built from it, the learning
drafts using those environments and their training job plans. Before new managed
use, Faraday checks the original export receipt, capture and review digests,
tenant, policy, task hash, approval state and expiry. Expiry blocks use even when
the cleanup worker has not run. Missing or inconsistent lineage fails closed.

| Operation | Current source approval required |
| --- | --- |
| View saved metadata, history or reports | No; records remain inspectable |
| Download linked artifact files | Yes, with download-authorization audit |
| Check recorded paths or preview a benchmark | Yes |
| Dispatch each benchmark request | Yes, together with its request journal |
| Create/change a learning draft from linked data | Yes |
| Prepare/download training inputs | Yes; a package is a separate copy |
| Approve a linked job plan | Yes |
| Submit a job | Before preflight and when atomically claiming submission |
| Export workload YAML | Yes; foundation-only YAML remains available |
| Cancel running jobs or erase artifacts/models | Not automatic |

Direct training/evaluation plans using a recognized managed `/datasets/ID/file`
path receive the same checks, even without learning-draft provenance. A missing
package at that managed path blocks authorization; it cannot turn into unlinked
data merely because local files disappeared. Manually
imported files, external paths, copied datasets and model deployments without a
preserved source link are outside this inventory. This does not prevent a host
administrator from copying files or deploying directly with other tools.

## What happens after withdrawal

Comparison provenance is another managed-use gate. A trace request recorded in a
workflow dev/test comparison is evaluation evidence, including historical captures
approved before this gate existed. New trace exports and new uses of environments
linked to those captures are blocked. The trace detail and source check explain the
reason. Capture hashes, approval history and already-created files remain intact;
external copies and already-trained models still need separate review.

Studio disables new-use controls and explains the source issue. Drafts show what
needs attention. A benchmark records `source_permission_blocked` and stops before
the next request authorization, keeping prior responses and budget accounting.
Job approval and apply return a conflict and do not claim a new submission.
An exact retry of an already-submitted plan returns its saved state.

Authorization and withdrawal serialize through the database for artifact downloads,
training-package exports, job approval/apply claims and each benchmark dispatch.
The lock is released before external work. An operation authorized first may
finish after withdrawal. Download audit means permission was granted, not that a
client received every byte. Job submission is not a cancellation mechanism.

Existing files, downloaded inputs, staged volumes, already-trained models and
backups remain separate copies. Review their retention and use manually. An
offline training package cannot check later revocation. Reconcile permissions
and credentials after a backup restore before accepting new traffic.

## Inspect affected work

Open **Where this trace is used** in Studio or call the operator-only endpoint
`GET /v1/traces/TRACE_ID/impact`. It lists export receipts, linked environment
packages, learning drafts and training/evaluation job plans. It scans actual
packages as well as records, including a package published before a build-audit
failure. Each collection is bounded to 200 examined entries; `truncated` or
`errors` means the inventory is incomplete. It is a current inventory, not a
complete external-copy history or an erasure receipt.

Independent imports explicitly say that no live inbox consent link is available.
For downloaded trace-export inputs, reconnect the original receipt on the same
operator:

```bash
faraday env build environment.json tasks.jsonl --trace-export EXPORT_ID
```

The import checks the receipt, exact reviewed recipe and task content before
publishing a linked environment. The API equivalent adds `trace_export_id` to
`POST /v1/environments/imports`. A `trace-export:` source reference without a
receipt link is blocked; older such copies must be rebuilt from the original
inbox. No approval digest or immutable source package is silently rewritten.
