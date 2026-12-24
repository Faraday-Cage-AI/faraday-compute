// Delivers a fixed set of synthetic spans through the real exporter.
// Run by tests/operator_contract.py against Python and Go operators; not a unit test.
import { ROOT_CONTEXT, trace, SpanStatusCode } from '@opentelemetry/api';
import { TracerProvider, BatchSpanProcessor } from '@opentelemetry/sdk-trace';
import { FaradaySpanExporter } from '../src/index.js';

const exporter = new FaradaySpanExporter({
  baseUrl: process.env.SDK_BASE_URL,
  capture: JSON.parse(process.env.SDK_CAPTURE),
  selection: {
    instrumentation_scope: 'synthetic.orders',
    span_names: ['orders.review', 'inventory.read', 'credit.check'],
    input_attribute: 'approved.input',
    output_attribute: 'approved.output',
  },
  tokenEnv: 'SDK_TRACE_TOKEN',
  maxAttempts: 4,
  exportTimeoutMillis: 10000,
});
const provider = new TracerProvider({
  spanProcessors: [new BatchSpanProcessor({ exporter, maxExportBatchSize: 2, scheduledDelayMillis: 50 })],
});
const tracer = provider.getTracer('synthetic.orders');

for (const order of ['SO-1042', 'SO-1043']) {
  const root = tracer.startSpan('orders.review', {
    attributes: { 'approved.input': `Can ${order} ship? Authorization: Bearer private-canary`, 'approved.output': 'Yes, ship it' },
  });
  const inside = trace.setSpan(ROOT_CONTEXT, root);
  const stock = tracer.startSpan('inventory.read', {}, inside);
  stock.end();
  const credit = tracer.startSpan('credit.check', {}, trace.setSpan(inside, stock));
  credit.setStatus({ code: SpanStatusCode.ERROR });
  credit.end();
  root.end();
}
// A rejected credential makes delivery fail; the exit report must still say how many arrived.
for (const finish of [() => provider.forceFlush(), () => exporter.forceFlush(), () => provider.shutdown()]) {
  try { await finish(); } catch { /* counted in the exporter statistics */ }
}
console.log(JSON.stringify(exporter.stats()));
