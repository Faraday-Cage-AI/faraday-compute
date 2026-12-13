// @ts-check

/**
 * Editable OpenTelemetry guide fields.
 *
 * @typedef {object} TraceOtelFields
 * @property {string} [language] `"node"` for the Node.js example; any other value gives Python.
 * @property {string} [mode] `"text"` selects the two approved text attributes; any other value is timing only.
 * @property {boolean} [access] Pass Cloudflare Access service credentials from the environment.
 * @property {string} scope Instrumentation scope (the tracer's name).
 * @property {string} operations Exact span names, one per line.
 * @property {string} input Request text attribute, read in `"text"` mode.
 * @property {string} output Reply text attribute, read in `"text"` mode.
 */

/**
 * Exporter selection derived from the guide fields.
 *
 * @typedef {object} TraceOtelSelection
 * @property {string} instrumentation_scope
 * @property {string[]} span_names
 * @property {string} [input_attribute]
 * @property {string} [output_attribute]
 */

/**
 * Validates the guide fields and returns the exporter selection.
 *
 * @param {TraceOtelFields} fields
 * @returns {TraceOtelSelection}
 * @throws {Error} With a user-facing message when a field is invalid.
 */
export function traceOtelSelection(fields) {
    const scope = fields.scope.trim(),
        names = fields.operations
            .split("\n")
            .map((name) => name.trim())
            .filter(Boolean);
    const valid = (/** @type {string} */ value) =>
        value.length > 0 &&
        value.length <= 160 &&
        // eslint-disable-next-line no-control-regex -- rejects C0 control characters
        !/[\u0000-\u001f]/.test(value) &&
        !/\p{Surrogate}/u.test(value);
    if (!valid(scope))
        throw new Error(
            "Enter the tracer's instrumentation scope, up to 160 characters.",
        );
    if (
        !names.length ||
        names.length > 32 ||
        names.some((name) => !valid(name))
    )
        throw new Error(
            "Enter 1–32 operation names, one per line, up to 160 characters each.",
        );
    if (new Set(names).size !== names.length)
        throw new Error("List each operation once.");
    /** @type {TraceOtelSelection} */
    const selection = { instrumentation_scope: scope, span_names: names };
    if (fields.mode === "text") {
        for (const [field, value] of /** @type {const} */ ([
            ["input_attribute", fields.input.trim()],
            ["output_attribute", fields.output.trim()],
        ])) {
            if (
                !valid(value) ||
                /password|passwd|secret|token|authorization|cookie|credential|api.?key/i.test(
                    value,
                )
            )
                throw new Error(
                    "Choose approved text attributes. Credential and secret fields cannot be selected.",
                );
            selection[field] = value;
        }
    }
    return selection;
}

/**
 * Builds the OpenTelemetry exporter example for the selected language.
 *
 * @param {TraceOtelFields} fields
 * @returns {string} Python source, or a Node.js ES module when `fields.language` is `"node"`.
 * @throws {Error} When the fields are invalid (see {@link traceOtelSelection}).
 */
export function traceOtelExample(fields) {
    if (fields.language === "node") return traceOtelNodeExample(fields);
    const selection = traceOtelSelection(fields);
    return `# Run from a checkout installed with: uv pip install '.[telemetry]'
# Synthetic fixture. No model or enterprise-system calls.
import json
import os
from pathlib import Path
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from faraday_compute.otel_exporter import FaradaySpanExporter

capture = json.loads(Path("application-capture.json").read_text())
if capture["evidence_kind"] != "synthetic":
    raise SystemExit("This fixture requires a synthetic capture policy.")
selection = ${JSON.stringify(selection, null, 4)}
exporter = FaradaySpanExporter(
    os.environ["FARADAY_TRACE_ORIGIN"],
    token_env="FARADAY_TRACE_TOKEN",
    capture=capture,
    selection=selection,
${
    fields.access
        ? `    access_client_id_env="CF_ACCESS_CLIENT_ID",
    access_client_secret_env="CF_ACCESS_CLIENT_SECRET",
`
        : ""
})
# For an existing application, attach this processor to its existing provider.
# This fixture creates a private provider; it does not replace the global one.
provider = TracerProvider()
provider.add_span_processor(BatchSpanProcessor(
    exporter, max_queue_size=128, max_export_batch_size=16,
    schedule_delay_millis=500,
))
tracer = provider.get_tracer(selection["instrumentation_scope"])
delivered = False
try:
    with tracer.start_as_current_span(selection["span_names"][0]) as root:
${
    fields.mode === "text"
        ? `        root.set_attribute(selection["input_attribute"], "Synthetic shipment question")
        root.set_attribute(selection["output_attribute"], "Hold this shipment for review.")
`
        : ""
}        if len(selection["span_names"]) > 1:
            with tracer.start_as_current_span(selection["span_names"][1]) as child:
${
    fields.mode === "text"
        ? `                child.set_attribute(selection["input_attribute"], "Synthetic inventory check")
                child.set_attribute(selection["output_attribute"], "Inventory is unavailable.")`
        : "                pass  # Synthetic child operation."
}
    # Provider flush can finish even when an exporter failed. Check both.
    drained = provider.force_flush(timeout_millis=3000)
    delivered = (
        drained and exporter.force_flush(timeout_millis=3000)
        and exporter.stats()["delivered"] == min(2, len(selection["span_names"]))
    )
finally:
    provider.shutdown()
print(json.dumps(exporter.stats()))
if not delivered:
    raise SystemExit("Delivery was not confirmed. Check the exporter counts and operator access.")
`;
}

/**
 * Builds the Node.js OpenTelemetry exporter example.
 *
 * @param {TraceOtelFields} fields
 * @returns {string} Node.js ES module source.
 * @throws {Error} When the fields are invalid (see {@link traceOtelSelection}).
 */
export function traceOtelNodeExample(fields) {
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
${
    fields.access
        ? `  accessClientIdEnv: 'CF_ACCESS_CLIENT_ID',
  accessClientSecretEnv: 'CF_ACCESS_CLIENT_SECRET',
`
        : ""
}});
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
${
    fields.mode === "text"
        ? `    root.setAttribute(selection.input_attribute, 'Synthetic shipment question');
    root.setAttribute(selection.output_attribute, 'Hold this shipment for review.');
`
        : ""
}    if (selection.span_names.length > 1) {
      const child = tracer.startSpan(selection.span_names[1], {}, trace.setSpan(ROOT_CONTEXT, root));
      try {
${
    fields.mode === "text"
        ? `        child.setAttribute(selection.input_attribute, 'Synthetic inventory check');
        child.setAttribute(selection.output_attribute, 'Inventory is unavailable.');`
        : "        // Synthetic child operation."
}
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
