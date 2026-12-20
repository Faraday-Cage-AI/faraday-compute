# Capture from application code

Per Datta's Compute build chat, 8 December 2026: collect traces across systems and
code without making setup difficult, and keep cost and governance central. The
SDK observes explicitly selected work. It does not connect to an ERP, initiate
business actions, retry tools or approve training examples.

Install this repository's package (`uv pip install .` from the checkout) on
Python 3.12 or later; applications still on Python 3.11 must upgrade first. Create
one client after worker processes fork, reuse it, and close it during shutdown.
For async applications, use `await asyncio.to_thread(traces.close)` at shutdown
so a bounded delivery wait does not block the event loop.
The package has not been published to a package registry by this change.

```python
import os
from faraday_compute.telemetry import TraceClient

traces = TraceClient(os.environ["FARADAY_TRACE_ORIGIN"], token_env="FARADAY_TRACE_TOKEN")
orders = traces.workload(
    project="synthetic",
    workflow="shipment-review",
    evidence_kind="synthetic",
    source_kind="code",
    source_ref="synthetic:order-service",
    code_revision="your-deployed-commit",
)


@orders.observe()
def check_order():
    return {"ready_to_ship": False, "reason": "credit_hold"}


check_order()
traces.flush()  # Optional at a controlled boundary, not on each request.
print(traces.stats())
traces.close()  # Application shutdown; default wait is at most two seconds.
```

This records a capture UUID, request context, code reference, timing and outcome. Function arguments,
return values, stream chunks and exception text are **not inspected** by the
default decorator. The decorator also handles `async def` functions. Exceptions and
cancellation still reach the application unchanged.

Create a scoped credential through **Add application** and use its approved capture
policy. The values above are an example; copy the generated setup for your workload.
`FARADAY_TRACE_ORIGIN` is an approved private operator HTTPS origin, with no path,
query, credentials or fragment. Store the scoped secret in `FARADAY_TRACE_TOKEN`.
The constructor's legacy default remains `FARADAY_API_TOKEN` for trusted host code;
select `token_env="FARADAY_TRACE_TOKEN"` for application access.
For an application on the same host, `http://127.0.0.1:8080` (or IPv6 loopback) is
accepted. Other plain HTTP destinations are rejected. TLS verification is enabled;
redirects and environment HTTP proxies are not used. Tokens are never put in URLs.

Company browser sign-in does **not** authenticate an SDK. Use a scoped credential,
not the broad operator credential. Cloudflare-protected origins also require a
separately approved machine-access policy and service credentials. The SDK supports
their HTTPS headers through explicit environment-name arguments. No edge grants or
network routes are created automatically. [Application access](application-access.md)
documents setup, limits, replacement and revocation.
Before instrumentation, use **Check connection** in that application's details or run
`faraday trace check-connection application-capture.json` from the service host.
It checks the exact policy and current allowance without sending a trace. See
[connection checks](application-access.md#check-before-capturing).

## Capture a workflow and its tool steps

Studio's **Capture from code or the CLI → Requests and tool calls** provides a
copyable example. A content-enabled application's setup uses its actual approved
policy. Start with one workflow, select the fields it needs, and review the
resulting trace before making training data. Generated examples execute the
fixture only for a synthetic capture policy. A customer policy requires replacing
the fixture and invoking the decorated function from the approved application;
copying setup code does not create customer-labeled synthetic examples.

Pass synchronous selectors to `observe(input=..., output=...)` and `tool(...)`.
Input and argument selectors receive the wrapped function's original positional
and keyword arguments; output and result selectors receive its returned value.
They run **only** when the workload policy allows the corresponding field.

```python
# orders is a workload created from the application's approved capture policy.
@orders.tool(
    name="erp.get_order",
    description="Read the order's credit status",
    arguments=lambda order_id: {"order_id": order_id},
    result=lambda order: {"credit_hold": order["credit_hold"]},
)
def get_order(order_id):
    return {"credit_hold": True}  # Synthetic fixture; replace with your code.


@orders.observe(
    input=lambda order_id: f"Can order {order_id} ship?",
    output=lambda answer: answer,
)
def check_order(order_id):
    order = get_order(order_id)
    return "No, it has a credit hold." if order["credit_hold"] else "Yes."


check_order("SO-1042")
```

This captures one workflow trace with the selected request, answer and tool step.
The tool's argument snapshot is taken before the application can mutate it;
selected results are copied when the call returns. Other object fields, headers,
credentials and exception messages are not inspected. Redaction still runs before
delivery. Selectors must be small, pure functions: their own execution time and
side effects cannot be bounded by the SDK. Selector errors or invalid/oversized
values omit **all** content for that invocation while preserving the application
return value. Inspect `suppressed_content` in delivery counters.

The same decorators work with `async def` and preserve cancellation and raised
application exceptions. Each observed invocation has an isolated context across
async tasks and threads. `asyncio.to_thread` carries the calling context; bare
threads and executors do not automatically inherit it. Decorated **tool** calls
must finish before their observed scope returns; late tool calls do not inspect
content. Separately observed child tasks create their own capture and retain the
parent request link even if they start after their parent finishes. Across
processes or network boundaries, instrument each service and explicitly pass
context as described in [linked requests](linked-requests.md). There is no
automatic HTTP instrumentation. For an already instrumented Python application,
use the optional [OpenTelemetry exporter](opentelemetry.md) with explicit scope,
operation and attribute selection.

Tool decorators attach inside an active `orders.observe()` or `orders.trace()` scope on the
**same workload object**. Calls outside it run normally without capture or selector
evaluation. Nested observed functions produce separate traces; the innermost
invocation receives its own tool steps. Explicit `with orders.trace()` scopes
also support `trace.tool(...)` for manually selected calls.

Current training environments represent up to eight **sequential** tool steps.
Nested/overlapping decorated tools, failed or cancelled tools (even if application
code catches the error), calls still running at workflow exit, or excess calls omit the entire trace's
content. This avoids presenting an incomplete path as a complete training example.
The application still executes its own calls once, in its original order; capture
does not serialize, await, retry or execute extra tools. A captured result is
evidence of what selected code returned, not independent verification of an ERP
state or business outcome. Manual review and existing data rights still apply.

Decorators reject generator functions. Use the metadata stream wrappers below;
content selectors and decorated tool capture are not provided for streams.
Request context is active only while a wrapped generator executes, including its
close/finalization, and is restored before each chunk is yielded to its caller.

## Streams and explicit content

Wrap a synchronous iterator with `orders.stream(iterator)`, or an async iterator
with `orders.astream(async_iterator)`. Iteration stays lazy. Normal exhaustion is
completed; errors are failed; cancellation or early `close()` / `aclose()` is
interrupted. Generator `send`/`throw` and async-generator `asend`/`athrow` are
forwarded. Use `contextlib.closing` / `aclosing` when consumers may break early.
Abandoned, unclosed streams do not guarantee a terminal trace. The SDK does not
replay a stream or automatically concatenate chunks into a response.

For field-level content capture, pass the existing `CaptureConsent` structure as
the workload's `consent` (see [capture policy](trace-inbox.md#capture-from-code)).
Then explicitly select values inside a scope:

```python
# approved_orders is a workload with reviewed input/output/calls consent.
with approved_orders.trace(trace_id=request_uuid, request_id=request_uuid) as trace:
    trace.input("Can synthetic order 1 ship?")
    trace.tool(
        name="erp.get_order",
        description="Recorded order state",
        arguments={"order_id": "1"},
        result={"credit_hold": True},
    )
    trace.output("No, it has a credit hold.")
    trace.usage(input_tokens=20, output_tokens=9)
```

`async with` also works. Unselected fields are ignored without inspecting their
values. Select actual recorded tool arguments/results; the SDK never invokes the
tool. Use a stable trace UUID for retries of the same capture. Queue retries reuse
the exact sanitized bytes. A separate application invocation gets a separate UUID
unless you explicitly provide one.

Selected content is copied with finite depth, size and call-count limits. Invalid,
oversized or excess content is omitted as a whole; it is never truncated into an
apparently complete training example. Common credentials are redacted before the
payload enters the delivery queue. `client_redactions` carries that information
to the server so redacted examples cannot be approved. This is not complete DLP.
Review permission, residency, data rights and retention before selecting content.

## Delivery boundaries

### Default: memory only

One daemon worker sends a finite in-memory queue (default 128 records, at most
64 KiB each, plus one in flight). No payload spool is written to disk. Capturing
does bounded local validation and serialization, but waits for no network or
storage I/O. A full queue drops the new trace. HTTP 429/5xx and transport failures
can retry at most three times; authentication, redirects and validation failures
are terminal. These retries only resend telemetry, never inference or tool calls.

Queued records are checked against a 30-second age before each attempt. This is
not a hard transport deadline: socket timeouts do not bound system DNS resolution
or an uncooperative custom transport. One stalled transport can occupy the worker;
queued records are discarded when it recovers or the client closes. `close()`
waits at most its configured timeout, drops remaining queued records and stops new
submissions. An in-flight send may still finish afterward. Abrupt process exit
can lose unsent records. No guaranteed-delivery or immediate-memory-erasure claim
is made. Close the client when disabling capture.

`stats()` exposes accepted, delivered, failed, dropped, pending and omitted-content
counts without payloads or exception strings. Check them in application health
monitoring. Counters reset with the process and are not a durable audit log. A client inherited
after a fork reports `forked: true` and refuses work; construct a new client there.
An explicit custom `transport` can support a local sink; transient failures must
raise `DeliveryError(retryable=True)`. Other failures are terminal.

### Optional: recover after restart

Choose **Recover after restart** in Studio's SDK setup, or explicitly pass an
outbox. This creates a local copy of the selected, sanitized payload. Use it only
when that storage location and retention are approved. It does not broaden the
capture policy or create network access.

```python
from faraday_compute.telemetry import TraceClient, TraceOutbox

traces = TraceClient(
    os.environ["FARADAY_TRACE_ORIGIN"],
    token_env="FARADAY_TRACE_TOKEN",
    outbox=TraceOutbox(
        directory=os.environ["FARADAY_TRACE_OUTBOX"],
        storage_ref=os.environ["FARADAY_TRACE_STORAGE_REF"],
    ),
)
```

Set `FARADAY_TRACE_OUTBOX` to a stable directory on an **approved encrypted local
volume**, one per service worker. Its parent must already exist. The SDK creates
the private directory (0700), database and lock (0600); existing paths must be
private and owned by the process user. Symlinked directories/files and hard-linked
files are rejected. This option supports Linux/macOS POSIX filesystems, not a
shared/network filesystem or object storage. Construct clients after forking.
Do not share one directory between processes, use a changing PID as its name, or
delete a directory while a client owns it. Use your deployment's stable worker
identity. A container needs a persistent volume for recovery across replacement.

`FARADAY_TRACE_STORAGE_REF` is your non-secret approval reference for this local
copy, not a permission grant or encryption key. SQLite is **not encrypted by the
SDK**. Keep this folder out of backups and provide its own storage lifecycle.
Remote trace withdrawal and credential revocation cannot erase an offline copy.
Expiry cleanup runs while the client runs and when it reopens; an application
that never restarts needs external cleanup. Secure deletion is best effort, not
forensic erasure of filesystem snapshots, journals or backups.

The outbox defaults to 128 pending records, 8 MiB of serialized payload, a
five-minute local lifetime and ten attempts per record. `TraceOutbox` accepts
`capacity` (1–1024), `max_bytes` (1 KiB–64 MiB), `max_age_seconds` (0.1–3600) and
`max_attempts` (1–20). These limits replace the client's **memory queue** limits
for durable delivery. The database has a separate bounded page budget; indexes,
free pages and a temporary rollback journal add storage overhead. This is not a
filesystem quota. Use an accurate system clock for persisted deadlines.

`submit` / `submit_outcome` returning true means the sanitized bytes were committed
locally, not received by the operator. Capture now waits for a local disk commit;
filesystem latency is not bounded by the SDK. It still does not wait for network.
Do not opt into synchronous disk writes on a latency-sensitive async path without
measuring them. Full queues reject new captures without evicting old ones. Storage
failures reject capture and expose `storage_available: false`; observed business
results and exceptions continue unchanged. Fix storage and reopen the client.

On restart, the worker resumes without a new application call. It retains the
exact payload, IDs, original expiry, attempt count and retry delay. Retry delays
grow from one second to at most a minute; numeric HTTP `Retry-After` is respected
up to the one-hour maximum lifetime. Outcomes wait for queued parent traces and
queued predecessor outcomes. A missing-parent 404 may retry within these limits;
other 4xx responses except 429 are terminal. Existing server idempotency prevents
an identical resend from creating another trace or outcome. No model, ERP or tool
call is replayed. This is bounded recovery, not guaranteed delivery.

The directory is pinned to the normalized HTTP origin, application credential,
optional Cloudflare service identity/secret and storage approval reference.
Only a hash of this binding is stored. Changed credentials or destination fail
closed even when the queue is empty. Drain under the original configuration or
stop the client, discard the old local copy under its retention policy and use a
fresh directory. Never silently migrate pending content to new credentials or a
new destination. Custom transports additionally require a stable `destination_id`;
the caller is responsible for keeping that declared sink and its permissions
unchanged, including its optional outcome transport.

`close()` bounds its delivery-drain wait. Local filesystem stalls can still delay
lock acquisition or storage operations. Pending records remain for restart instead
of being dropped. An in-flight send may finish afterward; the file lock remains
held until that worker exits. Reopening too early fails instead of starting a
second sender. Abrupt process exit releases the lock. An uncertain last attempt
can consume the remaining attempt budget even if it reached the server.

`stats()["outbox"]` reports queue bytes/count, next expiry (Unix time), records
recovered on this open, storage/worker health and persistent delivered, failed,
expired and exhausted counts. After close it is the last snapshot. Top-level
accepted/delivered/failed/dropped counts remain process-local, including replayed
deliveries in this process. Monitor both; these counters are not a delivery audit
or proof of complete workflow coverage. No payload or transport error text is
included. Hosted inference continues using its existing memory-only queue; this
SDK option does not enable a new disk copy in the hosted operator.

Storage implementation references: [SQLite durability settings](https://www.sqlite.org/pragma.html#pragma_synchronous)
and [POSIX file locking in Python](https://docs.python.org/3/library/fcntl.html#fcntl.flock).

## Hosted inference

In Studio's **Add an inference endpoint** flow, select **Capture request metadata
in the trace inbox** and choose the project, workflow and data origin. Review and
register the endpoint file as usual. This creates no model requests. Existing
endpoints remain unchanged and capture stays off by default. A changed capture
policy requires a new endpoint name because configurations are immutable.

The registered JSON uses an optional `trace` policy:

```json
{
  "trace": {
    "project": "synthetic",
    "workflow": "shipment-review",
    "evidence_kind": "synthetic",
    "source_kind": "inference",
    "source_ref": "inference:my-model"
  }
}
```

With a reviewed `trace.consent`, explicitly selected input/output/call fields are
also captured. The UI shows the selected content fields and retention before a
request is sent. Single-message input is recorded as text; multi-message input is
encoded as the native conversation JSON. Already-returned tool results and their
arguments are preserved. Requested tools without results are not invented as
executed steps. This is per-model-request evidence, not automatic reconstruction
of a whole business workflow or verification that a tool result is true.

Trace IDs link to the durable inference request ID. Endpoint name and model
revision come from the registered configuration. The audit actor is
`host-inference`, not an inferred human identity. Hosted API and environment
benchmarks share one queue; CLI inference and benchmark commands drain at shutdown.
The durable inference budget ledger remains independent of this best-effort queue.
Trace storage shares the operator's Postgres database; this isolation does not remove
CPU or storage contention, which still needs workload-level measurement.

**Trace inbox → Hosted inference capture** shows process-local delivery counters.
The authenticated API is `GET /v1/inference/trace-delivery`. External SDK queues
report their own counters and are not included in that panel. No live provider
or customer traffic has been qualified by the synthetic checks for this change.

## Attach a later result

Studio’s **Later outcomes** example correlates a request UUID with a later event.
Use `observe(trace_id=...)` and `work.outcome(...)` with explicit outcome consent.
See [later workflow outcomes](trace-outcomes.md) for stable event IDs, observation
times, delivery ordering, permissions, corrections and human review.
