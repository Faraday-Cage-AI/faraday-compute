# Follow a request across services

Per Datta's Compute build chat, 8 December 2026: collect traces across systems and
code, connect existing model inference, and keep setup simple. Each service can
now attach parent information to its own approved capture. Studio shows the
recorded steps under **Trace inbox → open a capture → View related work**.
**Developer tools → Connect services** includes a runnable synthetic HTTP example
with two independent capture clients and separate credentials.
For existing Python OpenTelemetry instrumentation, **Use OpenTelemetry** attaches
an optional [span exporter](opentelemetry.md). It preserves original trace and
parent IDs and names selected operations without inspecting content by default.

## One process

Nested `work.observe()` and `work.trace()` scopes automatically share request
context when their workloads use the same `TraceClient`, project and evidence
kind. Every invocation gets a random step ID and its own existing capture UUID.
Use `work.trace(parent=None)` to deliberately begin a new request. With a
decorator, `parent=lambda ...: None` explicitly resets the context.

Async tasks inherit context; bare threads and executors require an explicit
parent. Create clients after process fork. An inherited client does not acquire
the parent's capture locks or expose its active context. A new client does not
silently inherit another client's permissions or context.

## Between services

Create each service's workload from its own downloaded capture policy and scoped
credential. Keep linked work in the same project and evidence kind. Forward only
to an approved destination, using your existing HTTP client's normal controls:

```python
# Inside an observed sender function or an active orders.trace() scope:
headers = orders.propagation_headers()
# Add these to the explicitly chosen outbound request, not to every request.
```

The receiving service extracts the supplied header explicitly:

```python
from faraday_compute.telemetry import TraceContext


@inventory.observe(parent=lambda request: TraceContext.from_headers(request.headers))
def handle(request):
    return existing_handler(request)  # The service's existing business function.
```

The receiving capture gets a new step ID under the incoming parent. Invalid,
ambiguous or oversized headers are ignored, starting a new root. A selector
failure drops that capture and leaves business execution unchanged. Parsing a
header never enables content capture or changes credential limits.

`TraceContext.headers()` and `work.propagation_headers()` emit only `traceparent`.
The helper accepts the standard lowercase trace/parent IDs, validates nonzero
IDs, parses supported future-version prefixes, and emits version 00. It does
**not** implement a full OTel propagator or forward `tracestate` or `baggage`.
The sampled bit is preserved as metadata; it does not change Faraday capture
policy or authorize recording. See the primary
[W3C trace context specification](https://www.w3.org/TR/trace-context/) and
[OpenTelemetry context propagation guide](https://opentelemetry.io/docs/concepts/context-propagation/).

Use randomly generated IDs, not customer identifiers. Incoming context is
producer-reported, untrusted correlation. Ignore it at an untrusted boundary
with an explicit `parent=None` if links from that source are not wanted. It never
grants read access, establishes identity or proves that a claimed parent executed.
Each destination needs its own data approval and application authentication.
Browser company sign-in is not an SDK credential; an Access-protected origin
also needs an approved machine route. No route or credential is created by
copying the example.

## Inference

`POST /v1/chat/completions` accepts incoming `traceparent` for an endpoint that
already has an explicit trace policy. It links the inference capture to the
caller, preserving its capture UUID and idempotency key behavior. Header metadata
does not enable tracing on an endpoint without that policy, bypass authentication
or budget checks, or forward context/baggage to the model provider. Provider
requests are not retried because capture fails. Hosted inference continues to use
the existing bounded in-memory delivery queue.

## Reading related work

`GET /v1/traces/{capture_record_id}/related` is operator-only. Application
credentials cannot read this endpoint. It returns at most 100 metadata steps
from the same tenant store, project, evidence kind and distributed trace ID,
including the selected capture. Old captures without context return an empty
relationship view and remain individually readable.

The response reports `total`, `limit`, `truncated`, `missing_parents`,
`cycle_spans` and integrity `errors`. A missing parent can be undelivered,
unrecorded, outside this view, or beyond its limit. Ordering shows parent links,
not synchronized wall-clock timing. Per-step durations can overlap and are not
added together to claim end-to-end latency. A corrupt record is excluded; corrupt
anchor metadata fails the request. Duplicate span IDs in the same request,
project and evidence kind are rejected before consuming a credential's quota.

Withdrawal and expiry continue to remove content and block future exports.
Minimal audit metadata, including context IDs, remains under the existing trace
audit policy. The relationship response never includes prompts, answers, tool
results, reviewed targets or outcome notes. Linking captures does not merge
consent, create training examples, approve a target, replace business grouping or
change dataset split rules.

## Upgrade and delivery

Upgrade the operator before the SDK: older operators do not accept the new
optional `context` field. Older clients continue to work with the upgraded
operator. Existing stored records and queued payloads with no context preserve
their canonical shape and digest; no backfill invents relationships for old work.
The outbox stores the same context IDs across retries. Delivery remains bounded
and best-effort; a linked view is evidence of received captures, not proof that
every service or task was observed.
