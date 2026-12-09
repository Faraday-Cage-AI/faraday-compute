import { BatchSpanProcessor, type SpanExporter } from '@opentelemetry/sdk-trace';
import { FaradaySpanExporter } from '@faraday-compute/telemetry';

const exporter = new FaradaySpanExporter({
  baseUrl: 'https://operator.example.test',
  capture: { project: 'synthetic', workflow: 'review', evidence_kind: 'synthetic', source_ref: 'synthetic:test' },
  selection: { instrumentation_scope: 'synthetic.orders', span_names: ['orders.review'] },
}) satisfies SpanExporter;
new BatchSpanProcessor({ exporter, maxQueueSize: 128, maxExportBatchSize: 16 });
const counts: number = exporter.stats().delivered;
void counts;
