"use strict";

function traceOtelSelection(fields) {
  const scope = fields.scope.trim(), names = fields.operations.split("\n").map(name => name.trim()).filter(Boolean);
  const valid = value => value.length > 0 && value.length <= 160 && !/[\u0000-\u001f]/.test(value) && !/\p{Surrogate}/u.test(value);
  if (!valid(scope)) throw Error("Enter the tracer's instrumentation scope, up to 160 characters.");
  if (!names.length || names.length > 32 || names.some(name => !valid(name)))
    throw Error("Enter 1–32 operation names, one per line, up to 160 characters each.");
  if (new Set(names).size !== names.length) throw Error("List each operation once.");
  const selection = {instrumentation_scope: scope, span_names: names};
  if (fields.mode === "text") {
    for (const [field, value] of [["input_attribute", fields.input.trim()], ["output_attribute", fields.output.trim()]]) {
      if (!valid(value) || /password|passwd|secret|token|authorization|cookie|credential|api.?key/i.test(value))
        throw Error("Choose approved text attributes. Credential and secret fields cannot be selected.");
      selection[field] = value;
    }
  }
  return selection;
}

function traceOtelExample(fields) {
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
${fields.access ? `    access_client_id_env="CF_ACCESS_CLIENT_ID",
    access_client_secret_env="CF_ACCESS_CLIENT_SECRET",
` : ""})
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
${fields.mode === "text" ? `        root.set_attribute(selection["input_attribute"], "Synthetic shipment question")
        root.set_attribute(selection["output_attribute"], "Hold this shipment for review.")
` : ""}        if len(selection["span_names"]) > 1:
            with tracer.start_as_current_span(selection["span_names"][1]) as child:
${fields.mode === "text" ? `                child.set_attribute(selection["input_attribute"], "Synthetic inventory check")
                child.set_attribute(selection["output_attribute"], "Inventory is unavailable.")` : "                pass  # Synthetic child operation."}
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

function traceOtelFields() {
  const form = $("#trace-otel-form");
  return {language: form.dataset.language, mode: form.dataset.mode, access: form.dataset.access === "true", scope: $("#otel-scope").value, operations: $("#otel-operations").value,
    input: $("#otel-input")?.value ?? form.dataset.input, output: $("#otel-output")?.value ?? form.dataset.output};
}

function updateTraceOtelExample() {
  if (!$("#trace-otel-form")) return;
  try {
    $("#trace-otel-code").textContent = traceOtelExample(traceOtelFields());
    $("#trace-otel-error").textContent = "";
    $("#trace-otel-copy").disabled = false;
  } catch (error) {
    $("#trace-otel-code").textContent = "Choose valid operation and attribute names to prepare the example.";
    $("#trace-otel-error").textContent = error.message;
    $("#trace-otel-copy").disabled = true;
  }
}

function showTraceOtelGuide(mode = "metadata", fields = {}) {
  state.selected = {type: "trace-otel-help"};
  fields = {language:"python", access:false, scope:"synthetic.orders", operations:"orders.review\ninventory.read", input:"approved.input", output:"approved.output", ...fields, mode};
  const text = mode === "text", node = fields.language === "node";
  showDetail("Use the traces you already collect", "OPENTELEMETRY · " + (node ? "NODE.JS" : "PYTHON"), `<p class="trace-otel-lead">Choose the operations you need. Keep their parent links. Review the useful examples in Faraday.</p><div class="trace-setup-steps"><div><span>01</span><strong>Use your instrumentation</strong><p>Attach an exporter to your existing OpenTelemetry provider.</p></div><div><span>02</span><strong>Select what can leave</strong><p>Match exact operation names. Add text only with approved fields.</p></div><div><span>03</span><strong>Check delivery</strong><p>Inspect exporter counts, then open the captures in the inbox.</p></div></div><section id="trace-otel-form" data-language="${node ? "node" : "python"}" data-mode="${mode}" data-access="${!!fields.access}" data-input="${esc(fields.input)}" data-output="${esc(fields.output)}"><div class="trace-otel-languages" role="group" aria-label="Application language">${button("Python", "trace-otel-language", `data-language="python" aria-pressed="${!node}"`, node ? "secondary" : "primary")}${button("Node.js", "trace-otel-language", `data-language="node" aria-pressed="${node}"`, node ? "primary" : "secondary")}<span>${node ? "Node 22.15+ · SDK 3.1.2" : "Python 3.11+ · SDK 1.46.1"}</span></div><div class="button-row" role="group" aria-label="OpenTelemetry capture">${button("Timing only", "trace-otel-mode", `data-mode="metadata" aria-pressed="${!text}"`, text ? "secondary" : "primary")}${button("Approved text", "trace-otel-mode", `data-mode="text" aria-pressed="${text}"`, text ? "primary" : "secondary")}</div><p>${text ? "The capture policy must allow Requests and Replies. Only these two named text attributes are selected; other attributes, events and resource data are not sent." : "Record the operation, parent links, duration and span status. The exporter does not inspect attributes, events, resource data or exception messages."}</p><div class="trace-otel-fields"><label>Instrumentation scope<input id="otel-scope" maxlength="160" value="${esc(fields.scope)}"><small>The tracer's name, not the service name.</small></label><label>Operation names<textarea id="otel-operations" rows="3">${esc(fields.operations)}</textarea><small>One exact span name per line. No wildcard matching.</small></label>${text ? `<label>Request attribute<input id="otel-input" maxlength="160" value="${esc(fields.input)}"><small>Approved text only.</small></label><label>Reply attribute<input id="otel-output" maxlength="160" value="${esc(fields.output)}"><small>Missing or invalid selections omit all content for that span.</small></label>` : ""}</div></section><p class="form-error" id="trace-otel-error" role="status"></p><h3>Try the selected operations</h3><p>Download a synthetic application's policy as <code>application-capture.json</code>. Set <code>FARADAY_TRACE_ORIGIN</code> and its scoped <code>FARADAY_TRACE_TOKEN</code> in your environment, then run the example. Upgrade the operator before installing this adapter.</p><details class="trace-sdk-more"><summary>${node ? "Node.js" : "Python"} setup · updates as you type</summary><pre class="code" id="trace-otel-code"></pre></details><div class="button-row">${button("Copy OpenTelemetry example", "trace-otel-copy", 'id="trace-otel-copy"', "primary")}${button("Add application", "trace-linked-access")}${button("Cloudflare service headers: " + (fields.access ? "on" : "off"), "trace-otel-access", `aria-pressed="${!!fields.access}"`)}</div>${fields.access ? `<p class="hint">Set <code>CF_ACCESS_CLIENT_ID</code> and <code>CF_ACCESS_CLIENT_SECRET</code> for an already approved Service Auth policy. Headers are sent only to the selected HTTPS operator. This does not grant access.</p>` : ""}<p class="hint">${node ? "Install the adapter in your Node project: <code>npm install /path/to/faraday-compute/packages/telemetry-node</code>. Save the copied example as <code>capture-example.mjs</code>. Its comments include the SDK dependencies and run command." : "Install from your checkout with <code>uv pip install '.[telemetry]'</code>."} This example creates synthetic spans only. In your application, keep its existing provider and instrumentation; attach the exporter instead of running the fixture.</p><div class="trace-otel-notes"><p><strong>Bounded delivery.</strong> The example keeps up to 128 spans in the application's memory and exports batches of 16. Original span attributes can remain in that queue; selection and redaction happen before sending. ${node ? "The Node exporter additionally caps concurrent delivery at eight batches, 128 prepared captures and 1 MiB. " : ""}No local payload files are created.</p><p><strong>Separate access.</strong> Company browser sign-in does not authenticate an application. A protected operator URL also needs an approved machine route and explicit service-access credentials.</p><p><strong>Honest coverage.</strong> Unselected or unsampled operations stay out of Faraday. Span status is reported execution metadata, not a verified business outcome. Tool events are not converted into training actions.</p></div>`);
  updateTraceOtelExample();
}

async function traceOtelAction(action, button) {
  if (action === "trace-otel-help") return showTraceOtelGuide();
  if (action === "trace-otel-mode") return showTraceOtelGuide(button.dataset.mode, traceOtelFields());
  if (action === "trace-otel-language") {
    const fields = traceOtelFields();
    return showTraceOtelGuide(fields.mode, {...fields, language: button.dataset.language});
  }
  if (action === "trace-otel-access") {
    const fields = traceOtelFields();
    return showTraceOtelGuide(fields.mode, {...fields, access: !fields.access});
  }
  if (action === "trace-otel-copy") {
    await navigator.clipboard.writeText(traceOtelExample(traceOtelFields()));
    notify("OpenTelemetry example copied");
  }
}

document.addEventListener("input", event => {
  if (event.target.closest("#trace-otel-form")) updateTraceOtelExample();
});
