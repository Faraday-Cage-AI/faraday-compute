# Later workflow outcomes

Per Datta's Compute build chat, 8 December 2026: collect traces across systems and
code, turn enterprise work into useful training and evaluation examples, and keep
cost and data governance central. A response finishing is not proof that its
business task succeeded. Attach the later result to the original request, then
review the evidence before approving an answer.

## Start in Studio

In **Add application**, explicitly allow **Later outcomes** alongside any requests,
replies and tool calls you need. Download the approved policy and use the generated
Python example. Existing credentials and captures do not gain this permission.
For a local demonstration, **Try an example** now permits synthetic outcomes.

Open a trace and select **Add outcome**. Name the result being checked (for example,
`shipment-approved`), choose success/failure/inconclusive, and record its basis,
observation time and source reference. The basis distinguishes a reported system
record, human feedback and model judgment. None is independent verification of the
business state. A reference does not fetch an ERP record or authorize access to it.

**Correct outcome** appends a replacement for the same result name. Earlier records
remain visible as replaced. A correction cannot branch from an already-replaced
record. There is no automatic latest-value or reward calculation across signals.

## Connect a later event in Python

`observe(trace_id=...)` selects a UUID from the function's original arguments. Keep
that UUID with the business record and propagate it to the later event handler.
It does not alter the application's return value or automatically join distributed
traces. A bad selector drops that invocation's trace; the application still runs.
Selectors must be small, pure synchronous functions.

```python
# work is created from an approved policy that includes "outcomes".
@work.observe(trace_id=lambda order_id, request_id: request_id)
def check_order(order_id, request_id):
    return {"ready_to_ship": False}  # Replace with approved application code.


# In the later event handler, load these from the event's durable record.
queued = work.outcome(
    trace_id=request_id,
    outcome_id=event_id,
    signal="shipment-approved",
    value="failure",
    basis="system_record",
    observed_at=event_time,
    evidence_ref="shipment-event-1042",
    note="Shipment approval was denied because the credit hold remains.",
)
```

Use a stable UUID per outcome and **preserve the full payload, including observation
time**, when retrying. If `observed_at` is omitted, the SDK uses the current time;
calling the method again with the same ID would then change the payload. Internal
queue retries reuse the exact sanitized bytes. `queued=True` means accepted into
an in-memory queue, not stored. Use delivery counters and operator detail to check.

Traces and outcomes share one bounded queue and worker. In one client, a capture
queued first is attempted before its outcome. If the original capture was dropped,
failed, or has not yet arrived from another service, the outcome receives 404 and
is not automatically retried. There is no persistent event outbox. Application
operations are never retried by telemetry. A custom transport must explicitly
supply `outcome_transport`; outcome bodies are never sent to the capture callback.

## Permissions, limits and lifecycle

- The original capture must have explicit `outcomes` consent. It cannot be added
  retroactively. A consent policy allowing only outcomes can accompany a metadata
  trace; without request content it still cannot be approved for training.
- Application credentials can only write outcomes when their approved workload,
  provenance restrictions and exact consent match the parent capture. Matching
  credentials, including a replacement credential, may attach outcomes even if
  another producer recorded the trace. They receive a receipt, not read access.
- A credential's total and per-minute limits count new **traces plus outcomes**.
  The per-minute counter resets at the next UTC minute. A rate-limited request
  returns HTTP 429 with `Retry-After` rounded up to the next second, from 1 to
  60 seconds. Retry the same record after that delay.
  Identical outcome retries count once, even when the total allowance is exhausted.
  Revoked or expired credentials cannot retry. No permission or route is expanded.
- Outcomes use the original trace's expiry. Late results never extend retention.
  At most 16 outcomes, including corrections, can be recorded for one trace. Each
  request is at most 16 KiB; a note is at most 4,000 characters. Observation times
  require a timezone and cannot be more than five minutes in the future.
- Common secrets in notes are redacted before the SDK queues them and before server
  storage. Metadata containing detected secrets is rejected. This is not complete
  secret or PII detection. Redacted notes are marked for source review; they are
  not automatically blocked from human consideration or used as training targets.
- Withdrawal and expiry clear outcome bodies in the same transaction as original
  content and reviews. IDs, timestamps, actors, digests and audit tombstones remain.
  This does not erase downloads, built environments, datasets, models or backups.

## Review and export

The detail API returns `outcomes.items`, a history `digest`, and ID/digest references.
Send that digest as `outcomes_digest` with a human review. When outcomes exist, a
missing or stale digest returns 409. Studio includes it automatically. The saved
review and exported lineage record exactly which outcome references were present.
The original trace digest, runtime outcome, content and expiry remain unchanged.

Outcome notes and status values are **not exported as training targets**. The
reviewer's explicit answer remains the target. New evidence arriving after approval
shows an alert, but does not revoke the answer or change existing export contents.
Withdraw the trace if the approved answer should stop being eligible for future
exports, then handle any already-created copies separately.

## API and local CLI

`POST /v1/trace-outcomes` accepts `TraceOutcome`: `outcome_id`, `project`, original
upstream `trace_id` (not the inbox record ID), `signal`, `value`, `basis`,
`observed_at`, `evidence_ref`, optional `note` and optional `supersedes` outcome UUID.
The server stamps the authenticated actor and receipt time. Exact retries return
201 and the original receipt; changed content under the same UUID returns 409.
Unknown parents return 404; expired/withdrawn parents and capacity conflicts return
409; insufficient permission returns 403. Company-session writes retain CSRF checks.

```sh
faraday trace outcome outcome.json
faraday trace show INBOX_RECORD_ID
```

The CLI uses the configured local store. This feature creates no system connectors,
Cloudflare machine identities, model requests, reinforcement-learning rewards or
training runs. Those require separate configuration and qualification.
