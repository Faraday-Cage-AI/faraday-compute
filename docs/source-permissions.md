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

In **Trace inbox**, open a capture and select **Where this trace is used**.
**Download report** saves the current inventory as JSON. The operator API
returns the same data at `GET /v1/traces/TRACE_ID/impact`. The report includes
the approval and withdrawal history, expiry, linked environments, drafts,
job plans, managed runs, checkpoints and serving endpoints. It excludes the
content of the trace and reviewers’ notes.

After withdrawal, inspect **Runs to review** until shutdown is confirmed.
Check **File authorizations** for the operator, filename and time. Building
an environment can create an export receipt without a download. The operator
records a ZIP authorization only after validating permission and preparing the
archive. An audit failure blocks release. Earlier downloads may be missing.
Contact the listed operators to verify delivery and retire external copies
and backups separately. Faraday cannot recall those copies.

The operator checks both environment packages and build records. It scans
up to 1,000 export receipts before limiting matches. Lists show up to 200
entries. Environment, draft and job plan scans examine up to 200 entries each.
If `truncated` is true or `errors` is nonempty, check storage and the run
journal before concluding the review.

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
