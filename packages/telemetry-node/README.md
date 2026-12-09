# Faraday OpenTelemetry exporter for Node.js

Capture selected operations in Faraday without replacing your application's
instrumentation. Timing and parent links are the default. Text requires both
named attribute selectors and field-level consent in the application's policy.

Requires Node.js 22.15+. Tested against OpenTelemetry SDK 3.1.2 on Node 22 and 24
in CI. The adapter has no runtime dependencies. Install from a local checkout;
this package has not been published to npm:

```sh
npm install /path/to/faraday-compute/packages/telemetry-node
```

In Studio, open **Developer tools → Use OpenTelemetry → Node.js**. Select exact
scope and operation names, download a synthetic application's capture policy,
and copy the runnable example. Its comments include the fixture's SDK install
command. Use a scoped `FARADAY_TRACE_TOKEN` and an approved
`FARADAY_TRACE_ORIGIN`; browser sign-in is separate from application access.

Before capturing, open the application's **Check connection → Node.js** guide in
Studio. Its copied script uses the exported `checkTraceConnection` function:

```js
import { readFileSync } from 'node:fs';
import { checkTraceConnection } from '@faraday-compute/telemetry';

const result = await checkTraceConnection({
  baseUrl: process.env.FARADAY_TRACE_ORIGIN,
  tokenEnv: 'FARADAY_TRACE_TOKEN',
  capture: JSON.parse(readFileSync('application-capture.json', 'utf8')),
  // For an already approved service route, select both environment names:
  // accessClientIdEnv: 'CF_ACCESS_CLIENT_ID',
  // accessClientSecretEnv: 'CF_ACCESS_CLIENT_SECRET',
});
console.log(JSON.stringify(result, null, 2));
if (!result.ready) process.exitCode = 1;
```

Run this diagnostic from the service host. It makes one authenticated GET, verifies
the exact capture-policy fingerprint and reports expiry and remaining allowances.
It sends no trace content, never retries or follows redirects, does not reserve
capacity, and creates no exporter/provider. Receipts are limited to 8 KiB; upstream
error bodies are discarded. The default request timeout is 2 seconds, configurable
with `timeoutMillis` from 100 to 10000. `ready` is a point-in-time result, not proof
of subsequent delivery, capture coverage or data rights. Upgrade the operator if
the result is `not_supported`; see [application access](../../docs/application-access.md).

```js
import { readFileSync } from 'node:fs';
import { BatchSpanProcessor } from '@opentelemetry/sdk-trace';
import { FaradaySpanExporter } from '@faraday-compute/telemetry';

const exporter = new FaradaySpanExporter({
  baseUrl: process.env.FARADAY_TRACE_ORIGIN,
  capture: JSON.parse(readFileSync('application-capture.json', 'utf8')),
  selection: {
    instrumentation_scope: 'your.approved.tracer',
    span_names: ['orders.review', 'inventory.read'],
  },
});
const processor = new BatchSpanProcessor({
  exporter, maxQueueSize: 128, maxExportBatchSize: 16,
  scheduledDelayMillis: 500, exportTimeoutMillis: 3000,
});
// Add processor to spanProcessors where your existing provider is constructed.
// Preserve its other processors, sampling, resources and instrumentation.
```

The exporter does not register a global provider, install instrumentation or
change sampling. Only the exact scope/names are selected. It does not read raw
events, resources, links or exception messages. The application's own SDK queue
may hold original span attributes before export. Other exporters retain their
own destinations and policies.

HTTPS is required except for loopback IPs. TLS is verified. Redirects, implicit
environment proxies and HTML sign-in pages are not accepted. Cloudflare service
headers require explicit `accessClientIdEnv` and `accessClientSecretEnv` names
and an already approved Service Auth route. No access grants are created.

Delivery is bounded: three attempts and a two-second budget per batch by
default; at most eight concurrent batches, 128 prepared captures and 1 MiB
globally, with a 64 KiB limit per capture. Retries reuse sanitized bytes and
stable IDs. Temporary failures can still leave a partially received batch.
No durable outbox or payload files are created. `shutdown()` cancels pending
requests; flush the provider first at a controlled shutdown boundary.

Check `stats()` and the inbox, including omitted content, failed delivery,
invalid spans and rejected batches. An empty flush does not establish that a
capture was delivered. `forceFlush()` waits for exports active at that call
and checks their results plus the last completed batch; it does not drain the
provider's queue or prove lifetime delivery. Queue drops occur before export
and are not in these counts.

See the repository's
[Node integration and governance guide](https://github.com/Faraday-Cage-AI/faraday-compute/blob/main/docs/opentelemetry-node.md)
for field selection, propagated links, limits and compatibility. This is a
server-side adapter, not a browser SDK, OTLP receiver or automatic training-data
collector.
