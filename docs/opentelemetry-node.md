# Capture Node.js operations

Per Datta's Compute build chat, 9 December 2026: collect traces across systems
and code with a simple setup and explicit cost and data governance boundaries.
The native Node exporter adds a second application language to the existing
scoped capture API. Python and Node operations with a propagated W3C context
appear in the same request view, within one project and evidence kind.

## Setup

Upgrade the operator to the release with the optional `operation` field first
(PR #40 or later). Install the adapter in the Node application from this checkout:

```sh
npm install /path/to/faraday-compute/packages/telemetry-node
```

The package is `@faraday-compute/telemetry`, requires Node 22.15+, and has no
runtime dependencies. It is not published to npm by this change. CI exercises
Node 22 and 24 with OpenTelemetry API 1.10.0 and SDK 3.1.2. Older SDK versions
are not qualified. Use your application's existing SDK configuration; do not
blindly upgrade a production provider to run the fixture.

In **Developer tools → Use OpenTelemetry**, choose **Node.js**, enter the
tracer's instrumentation scope and exact operation names, and copy the setup.
The selection, approved attribute names and service-header choice remain when
switching languages. The example contains install/run commands, creates only
synthetic spans, and rejects a customer-data policy before reading credentials
or starting network delivery. It uses a private provider and explicit parent
context without changing the global provider or context manager.

For real applications, configure `FaradaySpanExporter` and its bounded
`BatchSpanProcessor` alongside existing processors **when the application's
provider is constructed**. SDK 3 does not expose Python's `add_span_processor`.
Preserve the application's sampler, context propagation, resources and other
instrumentation. The package [README](../packages/telemetry-node/README.md)
contains the integration fragment. The adapter never retries application
functions or makes model calls.

Use the workload's write-only credential and downloaded `application-capture.json`.
The policy is validated, normalized and copied at construction; caller mutations
cannot change it. All selected input/output attributes need corresponding
consent fields. Company browser sign-in does not grant application access.
For Cloudflare, an approved machine route and service credentials remain
separate prerequisites. Set `accessClientIdEnv` and `accessClientSecretEnv`
explicitly, using environment variable names only. See
[application access](application-access.md).

Before installing the exporter into live traffic, use the application's **Check
connection → Node.js** instructions in Studio. The standalone `checkTraceConnection`
function checks its origin, scoped credential, exact policy and current allowance.
It sends one read, creates no spans and never changes the application's provider.
See [connection checks](application-access.md#check-before-capturing).

## Data that leaves the application

By default the exporter only reads the selected operation name, instrumentation
scope, ended timing, status code and trace/span/parent IDs. No content attributes,
events, resources, baggage, links or status descriptions are read by the adapter.
Existing SDK processors and other exporters may access those fields separately.

Optional `input_attribute` and `output_attribute` select named own string
properties, without enumerating the attribute dictionary or invoking attribute
getters. Each string is nonblank, well-formed Unicode and at most 16,000 code
points. Missing/invalid selections or an encoded capture over 64 KiB omit all
selected content for that span. Common credentials are redacted before network
delivery. These rules do not detect every secret or personal identifier; choose
safe fields and keep the application's instrumentation bounded.

The default processor example holds up to 128 original spans in memory. Their
raw attributes may exist in that queue before the exporter selects/redacts them.
The exporter creates no payload files or durable outbox. Selected sanitized
buffers remain in memory during bounded delivery. The operator independently
checks consent, credential scope, limits, redaction and retention. Text still
needs review and business grouping before training/evaluation use.

`ERROR` maps to `error`, while `OK` and `UNSET` map to `completed`. These are
reported execution states, not proven business results. This adapter does not
convert span events into tool trajectories or infer training labels.

## Bounded delivery and failures

Native JS batch processors can export multiple batches concurrently during
flush. The adapter accepts up to eight active batches, 128 prepared captures
and 1 MiB total encoded data, and rejects an over-budget batch before it sends.
Use the example's batch size of 16. The SDK's original-span queue is separate
from these sanitized buffers. Default limits are three attempts, two seconds
per batch and two seconds per HTTP request. Timeouts accept 100–10,000 ms and
attempts 1–5. Request deadlines cancel the socket, including stalled responses.

Only HTTPS origins (or HTTP loopback IPs) are accepted. URLs cannot contain
credentials, paths, query strings or fragments. TLS verification is explicit;
global HTTP proxy configuration and redirects are not used. Delivery requires
HTTP 200/201 with JSON content type; a login page is a failure. Response bodies
are not retained. Retryable network errors, 429s and 5xx statuses retry within
the batch deadline, honoring numeric `Retry-After`. Other errors stop that batch.
Another concurrently active batch may still finish.

Retries preserve the encoded sanitized bytes and UUID v5 identity derived from
project, trace ID and span ID, matching the Python adapter. Repeated captures
do not consume server quota twice. A changed policy or content with the same ID
is a conflict, not an overwrite. UTF-8 encodings differ from Python's escaped
JSON bytes; do not treat the two SDKs as interchangeable producers of one retry.

`export()` reports a payload-free failure to the SDK callback. There is no
unbounded retry queue. Overload, shutdown cancellation, process loss, sampling,
and invalid or unselected operations may produce missing work in the inbox.
Flush the provider at a controlled boundary, inspect exporter counters, then
verify the received records. `forceFlush()` waits for exports active when it was
called and checks those results plus the last completed batch. It does not drain
the provider's queue, capture later work or prove all historical delivery. Empty
flushes can succeed, so the Studio fixture also checks expected delivery counts
and zero failed/invalid/rejected/omitted captures. `shutdown()` cancels active
requests and rejects new exports. Application shutdown must flush first if
delivery is desired.

## Interoperability and verification

Keep W3C context propagation at the application's existing trust boundary.
Trace IDs are producer metadata, not identity or an access grant. The adapter
preserves valid parent links; an omitted or unsampled parent is shown as missing.
It does not install network instrumentation or propagate credentials between
services. Each workload needs its own scoped policy and identity.

Tests run the real Python and Node SDKs against a real isolated operator HTTP
listener, using separate workload credentials and W3C propagation. They verify
the related view, redaction, stable identities, duplicate quota accounting and
cross-workload denial. Copied Studio examples execute in both modes and fail
on denied access or customer policies. Native Node tests cover SDK sampling,
queue flush concurrency, byte limits, redirects, login HTML, deadline cancellation
and unchanged business-call counts.

Primary SDK references:
[JavaScript exporters](https://opentelemetry.io/docs/languages/js/exporters/)
and [SpanExporter interface](https://open-telemetry.github.io/opentelemetry-js/interfaces/_opentelemetry_sdk-node.node.SpanExporter.html).
This release adds no OTLP receiver, collector route, external observability
export, new Access grants, GPU workload or customer-data transfer. Production
machine-route qualification and off-host backup/restore remain separate work.
