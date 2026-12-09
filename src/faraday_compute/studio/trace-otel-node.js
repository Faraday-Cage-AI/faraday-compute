"use strict";

function traceOtelNodeExample(fields) {
  const selection = traceOtelSelection(fields);
  return `// Node.js 22.15+ · OpenTelemetry SDK 3.1.2
// In your Node project, install from your local checkout:
// npm install /path/to/faraday-compute/packages/telemetry-node
// This fixture also uses: npm install @opentelemetry/api@1.10.0 @opentelemetry/sdk-trace@3.1.2
// Save as capture-example.mjs and run: node capture-example.mjs
// Synthetic fixture. No model or enterprise-system calls.
import { readFile } from 'node:fs/promises';
import { ROOT_CONTEXT, trace } from '@opentelemetry/api';
import { TracerProvider, BatchSpanProcessor } from '@opentelemetry/sdk-trace';
import { FaradaySpanExporter } from '@faraday-compute/telemetry';

const capture = JSON.parse(await readFile('application-capture.json', 'utf8'));
if (capture.evidence_kind !== 'synthetic') {
  console.error('This fixture requires a synthetic capture policy.');
  process.exit(1);
}
const selection = ${JSON.stringify(selection, null, 2)};
const exporter = new FaradaySpanExporter({
  baseUrl: process.env.FARADAY_TRACE_ORIGIN,
  tokenEnv: 'FARADAY_TRACE_TOKEN', capture, selection,
${fields.access ? `  accessClientIdEnv: 'CF_ACCESS_CLIENT_ID',
  accessClientSecretEnv: 'CF_ACCESS_CLIENT_SECRET',
` : ""}});
// For an existing application, add this processor where its provider is configured.
// Keep its other processors, sampling and instrumentation. Do not replace the provider.
// This fixture uses a private provider and explicit parent context.
const provider = new TracerProvider({ spanProcessors: [new BatchSpanProcessor({
  exporter, maxQueueSize: 128, maxExportBatchSize: 16,
  scheduledDelayMillis: 500, exportTimeoutMillis: 3000,
})] });
const tracer = provider.getTracer(selection.instrumentation_scope);
let delivered = false;
try {
  const root = tracer.startSpan(selection.span_names[0]);
  try {
${fields.mode === "text" ? `    root.setAttribute(selection.input_attribute, 'Synthetic shipment question');
    root.setAttribute(selection.output_attribute, 'Hold this shipment for review.');
` : ""}    if (selection.span_names.length > 1) {
      const child = tracer.startSpan(selection.span_names[1], {}, trace.setSpan(ROOT_CONTEXT, root));
      try {
${fields.mode === "text" ? `        child.setAttribute(selection.input_attribute, 'Synthetic inventory check');
        child.setAttribute(selection.output_attribute, 'Inventory is unavailable.');` : "        // Synthetic child operation."}
      } finally { child.end(); }
    }
  } finally { root.end(); }
  await provider.forceFlush({ timeoutMillis: 3000 });
  await exporter.forceFlush({ timeoutMillis: 3000 });
  const counts = exporter.stats();
  delivered = counts.delivered === Math.min(2, selection.span_names.length)
    && !counts.delivery_failed && !counts.invalid && !counts.rejected_batches
    && !counts.content_omitted;
} catch {
  // Do not print application payloads or raw transport errors.
} finally {
  await provider.shutdown();
}
console.log(JSON.stringify(exporter.stats()));
if (!delivered) {
  console.error('Delivery was not confirmed. Check the exporter counts and operator access.');
  process.exitCode = 1;
}
`;
}
