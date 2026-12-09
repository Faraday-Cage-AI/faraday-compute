# Use existing OpenTelemetry spans

Per Datta's Compute build chat, 9 December 2026: make it easy to collect traces
across systems and code, with cost and data governance central to the workflow.
The Python adapter sends explicitly selected, ended OpenTelemetry spans into
Faraday's existing trace inbox. Existing trace and parent IDs are preserved.
Studio shows each selected operation and its related work.

Node.js applications can use the [native Node exporter](opentelemetry-node.md)
and select **Node.js** in the same Studio setup. Parent links cross languages
when the application already propagates W3C trace context.

This is a native Python `SpanExporter`, not an OTLP receiver, collector bridge,
or outgoing export to an observability vendor. It does not install automatic
instrumentation, replace the global provider, sample additional work, inspect
resource attributes, or turn span events into executable tool paths.

## Start with timing

Upgrade the operator first. From this checkout, install
`uv pip install '.[telemetry]'`. The optional extra pins the tested
OpenTelemetry SDK to 1.46.1; the CPU operator does not require that extra.
The package is not published to a package registry by this change.

In Studio, open **Developer tools → Use OpenTelemetry**. Enter the existing
tracer's instrumentation scope and exact span names. The example updates as
you type. **Timing only** is the default. Use **Add application** to create a
scoped credential and download its policy as `application-capture.json`.
The copied example creates synthetic spans and refuses a customer-data policy.
It makes no model or enterprise-system requests.

For an actual application, keep its existing provider and instrumentation.
Attach the exporter during application setup, once per worker after fork:

```python
import json
import os
from pathlib import Path
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from faraday_compute.otel_exporter import FaradaySpanExporter


def attach_faraday(existing_provider):
    exporter = FaradaySpanExporter(
        os.environ["FARADAY_TRACE_ORIGIN"],
        token_env="FARADAY_TRACE_TOKEN",
        capture=json.loads(Path("application-capture.json").read_text()),
        selection={
            "instrumentation_scope": "your.approved.tracer",
            "span_names": ["orders.review", "inventory.read"],
        },
    )
    existing_provider.add_span_processor(
        BatchSpanProcessor(
            exporter,
            max_queue_size=128,
            max_export_batch_size=16,
            schedule_delay_millis=500,
        )
    )
    return exporter
```

Use literal approved names, not customer identifiers, prompts, URLs containing
secrets, or wildcard patterns. Matching is exact, with one scope and 1–32 names.
The application owns the provider's lifecycle and shutdown. The adapter does
not wrap or retry business functions. Other configured exporters keep their own
destinations and data policies; adding Faraday does not govern those exports.
See the primary [Python exporter documentation](https://opentelemetry-python.readthedocs.io/en/latest/sdk/trace.export.html)
and [OpenTelemetry SDK specification](https://opentelemetry.io/docs/specs/otel/trace/sdk/).

## Choose content explicitly

Without attribute selectors, the adapter does not access attributes, events,
resource data, exception messages or status descriptions. It records the fixed
capture policy, operation name, trace/span/parent IDs, duration and span status.
`ERROR` maps to `error`; otherwise an ended span maps to `completed`. That status
does not prove a correct answer, completed ERP transaction or business outcome.

Optional `input_attribute` and `output_attribute` select only named strings.
Each also requires the corresponding `input` or `output` consent in the capture
policy. Construction fails before delivery if that permission is absent.
For example, add `"input_attribute": "approved.input"` and
`"output_attribute": "approved.output"` to the selection only after reviewing
those exact fields. No standard `gen_ai.*` fields are enabled automatically.

Only plain, nonblank strings of at most 16,000 characters are accepted. Missing,
invalid or oversized selected content omits **all** content for that span;
metadata can still be delivered. Nonselected attributes are not enumerated.
The existing bounded serialization and secret redaction run before network
delivery. Common credential-field names are rejected, but redaction is not a
substitute for selecting safe fields. The server rechecks consent, redaction,
credential scope, retention and limits.

The processor's in-memory queue contains original OpenTelemetry spans before
selection. Those spans may contain attributes your application already recorded.
Configure instrumentation and span limits accordingly. This adapter creates no
payload files, durable outbox or additional queue. It does not copy events,
resource data, baggage, links, status descriptions or raw attribute dictionaries.
Approved text still needs an independent review and business grouping before
it can become training or evaluation data.

## Authentication and delivery

Use the application's write-only credential with its downloaded policy.
Browser company sign-in is separate. A Cloudflare-protected operator also needs
an approved machine route and service credentials. Pass their environment names
explicitly as `access_client_id_env="CF_ACCESS_CLIENT_ID"` and
`access_client_secret_env="CF_ACCESS_CLIENT_SECRET"`. This does not create an
Access policy, route or credential. The existing transport requires HTTPS except
loopback IPs, verifies TLS, and rejects redirects and implicit environment proxies.
Studio's **Cloudflare service headers** switch adds those environment-name
arguments to the example only when selected. It is off by default.
See [application access](application-access.md).

The defaults are three transport attempts, a two-second socket timeout and a
two-second export budget. `export_timeout_millis` accepts 100–10,000;
`max_attempts` accepts 1–5. A batch contains at most 128 spans and 1 MiB of encoded
captures, with each capture bounded at 64 KiB. Oversized batches fail before
sending. Use the example's 16-span export batches. Queue overflow, process loss,
unsampled spans and unselected operations are not recovered by this adapter.

One export runs at a time. Temporary transport failures retry the exact sanitized
bytes within the budget, honoring `Retry-After`; permanent failures do not retry.
The batch stops sending after the first delivery failure. Failure can follow
partial delivery. Retrying the same ended spans uses deterministic capture UUIDs
derived from project, trace ID and span ID, so received duplicates do not consume
quota again. Do not change their policy or selected content and expect a retry
to overwrite an existing capture. A conflict requires investigation.

`SUCCESS` means every selected, valid capture reached its configured transport.
With the HTTP transport, that means the operator acknowledged it. A local custom
transport is responsible for its own persistence and timeout contract. Invalid
span metadata makes the batch fail even if other valid spans were delivered.
An in-flight socket or custom transport can outlive the export budget; the budget
prevents later retries, not a hard wall-clock cancellation of an active request.

Inspect `exporter.stats()` for delivery failures, invalid spans, omitted content,
timeouts, rejected batches and successful sends. Counts describe attempts, so
duplicate successful exports increase `delivered`. Processor queue drops happen
before the exporter and are not in these counts. Provider `force_flush()` can
finish despite an exporter failure. The adapter's `force_flush()` waits for an
in-flight export and reports the **last completed batch**, not lifetime delivery
or receipt of unsent spans in the processor. Check both at a controlled boundary,
review the counters, and verify the inbox. Do not flush on every business request.

## Upgrade and provenance

The optional `operation` field requires this operator release. Records without
it retain their previous canonical payload and digest. No backfill invents
operation names. Captures use the existing [linked-request view](linked-requests.md)
within the same project and evidence kind. Parents that were not selected,
sampled or received appear as missing; per-step timing is not total latency.
Trace IDs are untrusted producer metadata, not identity or access grants.

Text retention, withdrawal and managed-source eligibility continue through the
existing inbox. This adapter does not control external observability storage,
backups, exported datasets or trained models. It does not qualify a production
application route, customer workflow, model, GPU deployment or cost claim.
