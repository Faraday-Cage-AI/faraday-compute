"use strict";

function traceLinkCard(record) {
  const context = record.body.context;
  return `<section class="trace-link-card"><div><span class="eyebrow">ACROSS SERVICES</span><h3>${context ? "Follow this request" : "Keep the next request connected"}</h3><p>${context ? "See the work linked to this step, then open each capture." : "This capture has no parent information. Add context to follow new requests across your services."}</p>${context ? `<code class="trace-context-id">${esc(context.trace_id)}</code>` : ""}</div>${button(context ? "View related work" : "Connect services", context ? "trace-related" : "trace-linked-help", context ? `data-id="${esc(record.id)}"` : "")}</section>`;
}

function traceLinkRows(data) {
  const items = [...(data.items || [])].sort((a, b) => a.span_id.localeCompare(b.span_id));
  const spans = new Set(items.map(item => item.span_id));
  const visited = new Set(), rows = [];
  const children = new Map();
  for (const item of items) {
    const siblings = children.get(item.parent_span_id) || [];
    siblings.push(item);
    children.set(item.parent_span_id, siblings);
  }
  function visit(item, depth, detached) {
    if (visited.has(item.span_id)) return;
    visited.add(item.span_id);
    rows.push({item, depth, detached});
    for (const child of children.get(item.span_id) || []) visit(child, depth + 1, detached);
  }
  for (const item of items) if (!item.parent_span_id) visit(item, 0, false);
  for (const item of items)
    if (item.parent_span_id && !spans.has(item.parent_span_id)) visit(item, 0, false);
  // A bounded graph can contain producer errors. Render every remaining step once.
  for (const item of items) if (!visited.has(item.span_id)) visit(item, 0, true);
  return rows;
}

function traceRelatedContent(data) {
  if (!data.context) return `<p class="method-note">This capture has no parent information. Older captures stay available as individual records.</p>${button("Connect services", "trace-linked-help")}`;
  const rows = traceLinkRows(data), cycles = new Set(data.cycle_spans || []);
  const warnings = [
    data.truncated ? `Showing at most ${data.limit} of ${data.total} indexed steps. This is a partial view.` : "",
    data.missing_parents?.length ? `${data.missing_parents.length} parent ${data.missing_parents.length === 1 ? "step is" : "steps are"} outside this view. They may be unrecorded, undelivered, in another project, or beyond this view's limit.` : "",
    cycles.size ? "Some parent links form a cycle. Check the producing service before relying on their order." : "",
    data.errors?.length ? `${data.errors.length} records failed integrity checks and are excluded.` : "",
  ].filter(Boolean);
  return `<section class="trace-linked-summary"><div><span class="eyebrow">ONE REQUEST</span><h3>${rows.length} recorded ${rows.length === 1 ? "step" : "steps"}</h3><p>${esc(data.project)} · ${esc(data.evidence_kind)} · ${new Set(rows.map(row => row.item.source_ref)).size} source references</p></div><code class="trace-context-id">${esc(data.context.trace_id)}</code></section>${warnings.map(text => `<p class="alert-box" role="status">${esc(text)}</p>`).join("")}<ol class="trace-linked-list" aria-label="Related request steps">${rows.map(({item, depth, detached}) => {
    const relation = cycles.has(item.span_id) ? "Cycle in parent links" : detached ? "Connected to a cycle" : item.parent_span_id ? `Child of ${short(item.parent_span_id)}` : "Root step";
    return `<li class="trace-linked-step trace-depth-${Math.min(depth, 3)}${item.id === data.anchor_id ? " is-current" : ""}"><span class="trace-step-dot" aria-hidden="true"></span><div class="trace-step-main"><div class="trace-step-title"><button class="row-button" data-action="trace-open" data-id="${esc(item.id)}">${esc(item.operation || item.workflow)}</button>${item.id === data.anchor_id ? '<span class="trace-current">Selected</span>' : ""}</div><p>${item.operation ? `${esc(item.workflow)} · ` : ""}${esc(item.source_kind)} · ${esc(item.source_ref)}</p><div class="trace-step-meta"><span>${esc(relation)}</span><code title="Step ID">${esc(item.span_id)}</code>${item.code_revision ? `<span>Code ${esc(short(item.code_revision))}</span>` : ""}${item.model ? `<span>${esc(item.model)}</span>` : ""}</div></div><div class="trace-step-result"><strong>${item.duration_ms == null ? "No timing" : `${esc(item.duration_ms)} ms`}</strong>${badge(item.outcome)}${badge(item.status)}</div></li>`;
  }).join("")}</ol><p class="method-note">Parent links are reported by each service. Durations can overlap; this view does not measure total request latency. Each capture keeps its own permissions and review. Linking steps does not approve them for training.</p><div class="button-row">${button("Back to capture", "trace-open", `data-id="${esc(data.anchor_id)}"`)}${button("Connect another service", "trace-linked-help", "", "text-button")}</div>`;
}

async function showTraceRelated(id) {
  const epoch = state.epoch, selection = {type: "trace-related", id};
  state.selected = selection;
  showDetail("Related work", "REQUEST DETAILS", '<p role="status" id="trace-related-loading">Loading recorded steps…</p>');
  const current = () => epoch === state.epoch && state.selected === selection && $("#detail-dialog").open && $("#trace-related-loading");
  try {
    const data = await api(`/v1/traces/${id}/related`);
    if (current()) showDetail("Related work", "REQUEST DETAILS", traceRelatedContent(data));
  } catch (error) {
    if (current()) showDetail("Related work", "REQUEST DETAILS", `<p class="alert-box" role="alert">${esc(error.message)}</p>${button("Try again", "trace-related", `data-id="${esc(id)}"`)}`);
  }
}

function traceLinkedExample() {
  return `# Synthetic HTTP handoff. No ERP, model or paid provider calls.
# Download two approved synthetic policies in the same project.
import json
import os
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from faraday_compute.telemetry import TraceClient, TraceContext

sender_policy = json.loads(Path("sender-capture.json").read_text())
receiver_policy = json.loads(Path("receiver-capture.json").read_text())
if any(p["evidence_kind"] != "synthetic" for p in (sender_policy, receiver_policy)):
    raise SystemExit("This fixture requires two synthetic capture policies.")
if sender_policy["project"] != receiver_policy["project"]:
    raise SystemExit("Choose two synthetic policies in the same project.")

origin = os.environ["FARADAY_TRACE_ORIGIN"]
with (
    TraceClient(origin, token_env="FARADAY_SENDER_TOKEN") as sender,
    TraceClient(origin, token_env="FARADAY_RECEIVER_TOKEN") as receiver,
):
    orders = sender.workload(**sender_policy)
    inventory = receiver.workload(**receiver_policy)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        @inventory.observe(parent=lambda self: TraceContext.from_headers(self.headers))
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"available":false}')

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        @orders.observe()
        def check_order():
            # Forward only traceparent, only to this explicitly chosen service.
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/inventory",
                headers=orders.propagation_headers(),
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                return json.load(response)

        assert check_order() == {"available": False}
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    sender.flush()
    receiver.flush()
    print(json.dumps({"sender": sender.stats(), "receiver": receiver.stats()}))
`;
}

function showTraceLinkedGuide() {
  state.selected = {type: "trace-linked-help"};
  showDetail("Follow a request across services", "CAPTURE FROM CODE", `<div class="trace-setup-steps"><div><span>01</span><strong>Approve each service</strong><p>Create separate application credentials and capture policies in the same project.</p></div><div><span>02</span><strong>Pass one header</strong><p>Send the active traceparent to an approved destination. Read it at the receiving service.</p></div><div><span>03</span><strong>Open related work</strong><p>Choose a capture in the inbox and follow its parent links.</p></div></div><div class="trace-handoff"><section><span class="eyebrow">SENDER</span><pre class="code">headers = orders.propagation_headers()</pre><p>Use these headers on your existing request. They contain no credentials or application content.</p></section><span aria-hidden="true">→</span><section><span class="eyebrow">RECEIVER</span><pre class="code">parent = TraceContext.from_headers(request.headers)
with inventory.trace(parent=parent):
    ...  # Your existing work</pre><p>The receiving service uses its own capture policy.</p></section></div><h3>Try two services locally</h3><p>This example starts a temporary HTTP service on loopback and sends two metadata captures to your configured operator. It makes no ERP or model request.</p><ol><li>Install the checkout with <code>uv pip install .</code>.</li><li>Download two synthetic capture policies as <code>sender-capture.json</code> and <code>receiver-capture.json</code>.</li><li>Set <code>FARADAY_TRACE_ORIGIN</code>, <code>FARADAY_SENDER_TOKEN</code> and <code>FARADAY_RECEIVER_TOKEN</code> in your environment. Use the separate credential for each policy.</li></ol><details class="trace-sdk-more"><summary>Python example</summary><pre class="code" id="trace-linked-code">${esc(traceLinkedExample())}</pre></details><div class="button-row">${button("Copy linked example", "trace-copy-linked", "", "primary")}${button("Application access", "trace-linked-access")}</div><p class="hint">Browser company sign-in does not authenticate these clients. Cloudflare-protected origins need a separately approved machine route. Use the SDK's explicit service-access credential options when that route is ready.</p><p class="method-note">Nested work on one client links automatically within the same project and evidence kind. Across services, forwarding is explicit. Only traceparent is supported; baggage and tracestate are not forwarded. Untrusted headers never grant data access or permission to capture content.</p>`);
}
