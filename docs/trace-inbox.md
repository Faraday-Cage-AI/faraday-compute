# Trace inbox

Record useful work, review the answer, then export approved examples. The inbox is
an explicit capture API and review screen. The [Python SDK](trace-sdk.md) captures
selected application workflows in the background. Registered inference endpoints
can opt in to the same inbox. Neither attaches to customer systems or runs tools.

This implements the first slice of FC-12 / execution order 11 in Roma, per Datta's
Compute build chat on 8 December 2026: collect traces across systems and code,
keep setup easy, and treat data governance and cost as rollout requirements.

## Try the complete review flow

Open **Trace inbox → Try an example**. The synthetic shipment answer says an order
can ship, while the recorded ERP result has `credit_hold: true`. Open the tool
results, write the correct answer, choose a group such as `order-SO-1042`, and
approve the example. The recorded answer remains unchanged.

**Export reviewed examples** produces a ZIP with `tasks.jsonl`, `environment.json`,
`lineage.json` and a README. After accumulating enough independent business groups:

```sh
faraday env build environment.json tasks.jsonl
```

Environment build checks duplicate inputs and nonempty train/dev/test partitions.
Related records must use the same group. One example demonstrates review and
export, but cannot create three independent partitions or establish model quality.
Training and evaluation continue through the existing Environments workflow.

## Capture from code

Send `POST /v1/traces` with a [scoped application credential](application-access.md) and a stable UUID
for each project/request pair. Keep the same UUID when retrying an uncertain
submission. An identical sanitized record returns the original; different content
under the same key returns 409. Withdrawal and expiry cannot be undone by a retry.
Studio also preserves the UUID while a record form remains open.

The default is metadata only:

```json
{
  "trace_id": "a97210be-8af0-4dd4-a0f5-f64d44ac8f64",
  "project": "synthetic",
  "workflow": "shipment-review",
  "evidence_kind": "synthetic",
  "source_kind": "application",
  "source_ref": "synthetic:order-1042",
  "model": "registered-model-name",
  "outcome": "completed",
  "duration_ms": 320
}
```

Optional metadata includes `code_revision`, `release`, `request_id`, input/output
token counts, and `outcome` (`completed`, `error`, `interrupted`). Do not put
request content or credentials in metadata fields. No arbitrary metadata bag is accepted.

To store content, add both `content` and `consent`:

```json
{
  "content": {
    "input": "Is order SO-1042 ready to ship?",
    "output": "Yes.",
    "calls": [{
      "name": "erp.get_order",
      "description": "Read a recorded order",
      "arguments": {"order_id": "SO-1042"},
      "result": {"credit_hold": true}
    }]
  },
  "consent": {
    "fields": ["input", "output", "calls"],
    "retention_days": 7,
    "redaction_ref": "Synthetic example; no customer or personal data",
    "policy": {
      "tenant": "demo",
      "project": "synthetic",
      "principals": ["workflow-reviewers"],
      "approved_by": "data-owner",
      "rights_ref": "Approval reference",
      "allowed_uses": ["training", "evaluation"]
    }
  }
}
```

Use the actual configured tenant/project and real permission records. Capture
fields are an exact allowlist; unexpected fields are rejected, not silently stored.
Reference-only permission supports review but cannot export training/eval examples.
`SourcePolicy` is an operator declaration, not proof of rights or individual-user
authorization. Every authenticated operator can access this tenant's inbox.

Redact **before sending**. The SDK and server remove common credential keys,
bearer tokens, JWTs, private keys and common API-key patterns before storing content.
This is not complete PII or secret detection. Any redaction of original trace content prevents approval;
review the source and submit a newly sanitized trace. Secrets found in metadata
or a reviewed target are rejected. The SDK sends `client_redactions` so upstream
redaction also blocks approval. Counts include matching operations across both
passes, not necessarily distinct secrets. API validation errors do not echo source content.

## Review and exports

Traces linked to managed workflow comparisons show their original dev/test partition
and an **Open comparison report** action. They remain evaluation evidence, even if
the endpoint's general source policy permits training. The server rejects training
approval and managed export for these records; Studio leaves inspection, rejection
and withdrawal available. Ordinary application captures keep the existing review
flow. Provenance comes from the comparison request journal, not a producer-supplied
tag, and missing or damaged provenance is not a training permission.

Legacy approved captures keep their history, but cannot enter new exports or new
managed uses of linked environments. This restriction does not erase existing files,
downloads or trained models. See [comparison recording](workflow-environments.md#benchmark-with-a-request-budget).

`GET /v1/traces` returns metadata in newest-first pages of 100. Use `next_cursor`
as `?after=CURSOR`. Detail endpoints contain consented content; lists do not.
All routes require authentication and return `Cache-Control: no-store`.

Studio checks the latest inbox page, delivery, credential and retention summaries
every ten seconds while the inbox is visible. Sidebar and browser-history navigation
check again. The last-check time distinguishes the loaded snapshot from a current
read. Filters, search selection and open reviews are preserved. Search and counts
cover the loaded records, not a server-wide total.

Updates pause during a dialog, while hidden or offline, and when you choose
**Pause updates** or **Load more traces**. Browsing older pages preserves your place;
**Back to latest** explicitly replaces that history view with the newest page.
Closing a review or returning to the tab resumes checks unless you paused them or
are browsing history. Open trace details and edited answers are not rewritten by a
background read; reopen a detail to retrieve its latest state before review.

Temporary failures retain the last snapshot and retry after 2, 5, 15 and 30 seconds,
then show **Updates stopped** until explicit retry or a new visit. Permission errors
are not automatically retried; rejected authentication clears the session's records.
Each metadata read has a ten-second timeout, with no next poll until it settles.
Navigation, disconnect and newer reads invalidate old responses. Already-started
HTTP reads can finish, but their stale results are ignored. These checks never
repeat capture, review, training, inference, or any other write, and cannot prove
that every application event was delivered.

| Route | Effect |
| --- | --- |
| `POST /v1/trace-outcomes` | Append a permitted later result, up to 16 KiB |
| `POST /v1/traces` | Store one explicit record, up to 64 KiB |
| `GET /v1/traces/{id}` | Content, review, actor history and affected export IDs |
| `POST /v1/traces/{id}/review` | Approve/reject the current original digest once |
| `POST /v1/traces/{id}/revoke` | Remove inbox content/review and block future export |
| `POST /v1/traces/exports` | Record a reviewed snapshot and its lineage |
| `GET /v1/traces/exports/{id}` | Recheck eligibility and download the snapshot ZIP |
| `GET /v1/traces/retention` | Read cleanup health, last completed check and due count |
| `POST /v1/traces/retention/check` | Run one bounded cleanup batch as the signed-in operator |

Review body:

```json
{
  "digest": "COPY_THE_CAPTURE_DIGEST",
  "decision": "approve",
  "expected": "No. Resolve the credit hold before shipping.",
  "group": "order-SO-1042",
  "metric": "exact_match",
  "review_ref": "Reviewed order credit hold"
}
```

Rejection uses `decision: reject` and omits `expected` and `group`. Interrupted,
failed, metadata-only and redacted traces cannot be approved. The authenticated
company email is recorded as the actor. Bearer access is labeled `operator-token`;
local CLI actions are labeled `local-operator`. Neither creates a named reviewer
identity or separates review permissions from operator access.

Export body: `{"name":"reviewed-workflow","trace_ids":["CAPTURE_ID"]}`. Select
up to 100 approved records from one workflow, evidence kind and identical data-use
policy. Training and evaluation permissions are both required. Exports are
idempotent for the same content/name and retain IDs/digests, not another content copy.

## Build an environment in Studio

Choose **Build environment** in the Trace inbox, or **Use reviewed traces** in
Environments. Choose a workflow and adjust the selected examples. Studio groups
loaded examples by workflow, evidence kind and identical permissions, and selects
up to the first 100. Load older records in the Trace inbox before selecting them.

The preview shows task and business-group counts for training, development and
test, the original data-use approvals, tools and earliest source expiry. It writes
no package or export record and sends no model requests. Empty partitions block
the build; bring more independent groups rather than changing the split seed or
relabeling related work. Populated partitions do not establish representative
coverage or sufficient sample size.

After acknowledging that the environment is a separate retained copy, build it
in the same workspace. Approval, expiry, consent, source/review integrity and the
preview digest are rechecked. The package preserves capture/review hashes,
reviewer attribution and its export receipt in `trace_source`; existing task
lineage maps each task back to its trace. The original policy is carried forward.
From the result, check recorded paths, compare models, or draft native workflow
SFT/RL training. Building neither calls a model nor provisions compute.

The export receipt is committed before file publication. Publication is serialized
against trace withdrawal, and the completion audit follows it. Files and the database
are separate stores: a failure can leave a receipt or a complete package without
the final audit event. Check the previewed environment ID after an interrupted
response. Retrying the same eligible selection reuses the package and records the
missing completion event without duplicating export/build audit events.

Source expiry or withdrawal blocks new builds, linked artifact downloads, local
verification, learning-draft changes, training-input packages, workload YAML
exports, job approval/submission and each new benchmark request. Saved files,
drafts and plans remain readable for audit. Independent imports retain their
explicit operator-declared policies and have no live inbox consent link.

Checks and operation authorization commit in the same short database transaction
for downloads, training packages, job approval/claim and benchmark request
journaling. Network calls happen afterward. Withdrawal cannot cancel a call or
job that was already authorized, remove downloaded/staged copies, erase files or
unlearn a trained model. Review running work, external copies and backups
separately. A previously submitted job retry returns its state without resubmitting.
Restoring an old backup can restore stale permission: reconcile before reopening
traffic. [Source checks and affected-work inventory](source-permissions.md).

A trace-export ZIP can be rebuilt on its original operator with
`faraday env build environment.json tasks.jsonl --trace-export EXPORT_ID`.
This reconnects the original receipt and checks the exact approved recipe and
tasks. A trace-export reference without its receipt link is blocked; it must not
silently become an independent import.

API: `POST /v1/traces/environment-plan` accepts the same `name` and `trace_ids` as
an export. `POST /v1/traces/environments` also requires `approved_plan` (the preview
digest) and the literal `acknowledge_copy: true`. Both require operator access;
application ingestion credentials cannot use them. Local CLI equivalents:

```bash
faraday trace environment-plan selection.json
faraday trace environment-build selection.json --approved-plan PREVIEW_DIGEST --acknowledge-copy
```

## Retention and withdrawal boundaries

Content retention is 1–30 days, measured from server capture time. Records without
a content policy expire after seven days; a supplied policy's retention also
applies to metadata-only captures. Every access, review and export checks expiry.

The running operator starts cleanup automatically, checks every minute, and
removes expired content, consent references and reviewed answers in batches of
100. With more overdue records it yields between batches and continues; storage
failures retry on the next scheduled check. Expiry and its per-record audit event
commit together. A durable checkpoint records the latest completed sweep, its
actor and count. It records cleanup progress, not physical erasure.

Studio's **Retention** panel shows the current worker state, last completed check
and number waiting. **Check now** runs one batch without changing anyone's policy.
The read-only status endpoint does not expire records as a side effect. It reports
storage failures or a worker that has stopped or missed its expected progress.
Refresh to update the UI; this does not install external alerts. Application trace
credentials cannot read or trigger cleanup. Company-session checks retain the same
Origin/CSRF protection as other writes.

Cleanup is part of the API application's lifespan, not a separate cron service.
It cannot run while the operator is stopped and resumes when it starts. A custom
ASGI server must enable lifespan events. Database lock waits are limited to one
second for cleanup, and failure details in responses/logs omit exception text.
Backlog and storage availability affect completion time; this is not a hard
deletion deadline. Existing access-time expiry checks remain in place, so overdue
records cannot be reviewed/exported while cleanup catches up.

For local administration, `faraday trace retention` reads stored cleanup evidence
and due counts; it does not establish that a worker is running.
`faraday trace purge` clears all currently due inbox records and reports its count. The live API
status also reports this process's worker state; its failure counter resets when
the process restarts.

Withdrawal body: `{"digest":"CAPTURE_DIGEST","reason":"consent_withdrawn"}`.
Other reasons are `not_useful` and `incorrect_capture`. Withdrawal removes active
inbox content and review while retaining bounded metadata, digest and audit
tombstones so retries cannot revive the record. Prior export IDs remain visible;
those exports cannot be downloaded again. The inbox caps records at 10,000 and
exports at 1,000; reaching either limit requires operator maintenance. Automatic
archiving/rotation is not implemented.

These are **logical inbox controls**, not complete erasure. Previously downloaded
copies, imported datasets, already-trained artifacts, browser memory, database
history retained for point-in-time recovery and offline backups need separate removal or review. Restoring an older
backup can restore old consent state; apply current revocations before reopening
it. There is no cross-artifact revocation journal or downstream model unlearning.
These gaps keep FC-12 and governance ticket 03A open before customer rollout.

## Local CLI

```sh
faraday trace record trace.json
faraday trace list
faraday trace show CAPTURE_ID
faraday trace review CAPTURE_ID review.json
faraday trace export selection.json examples.zip
faraday trace revoke CAPTURE_ID withdrawal.json
faraday trace purge
faraday trace retention
```

Commands use `FARADAY_DATA_DIR` / `FARADAY_TENANT` on the operator host, not a remote
Studio URL. Capture prints only the ID, status, digest, expiry and redaction count.
Export creates a new mode-0600 file and refuses overwrite. Source/reference values
are plain data; the service does not open paths, fetch URLs, execute code or call
customer tools supplied in a trace.

Sync/async function instrumentation, streaming iterator capture and bounded
background SDK delivery are available with explicit workload selection. Hosted
inference capture is off unless its immutable endpoint configuration enables it.
Delayed business outcomes, OTel export, workload-scoped credentials, reviewer RBAC
and downstream revocation remain follow-up work. Delivery is best-effort and is
not an audit or billing ledger; inspect its counters before relying on coverage.

## Later business results

Attach results from systems, people or models without changing the original
request. Studio displays reported evidence and append-only corrections. Review
binds the visible outcome history; later evidence does not silently rewrite an
approved target. See [later workflow outcomes](trace-outcomes.md) for permissions,
API/SDK setup and withdrawal behavior.
