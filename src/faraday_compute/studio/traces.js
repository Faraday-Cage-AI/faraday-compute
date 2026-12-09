"use strict";

function traceRetentionRequest() {
  return api("/v1/traces/retention").catch(() => ({
    state: "unavailable",
    inbox: null,
    last_cleanup: null,
  }));
}

async function refreshTraceData() {
  const epoch = state.epoch;
  const retention = traceRetentionRequest();
  const [traces, traceDelivery, traceCredentials, traceRetention] =
    await Promise.all([
      api("/v1/traces"),
      api("/v1/inference/trace-delivery"),
      api("/v1/trace-credentials"),
      retention,
    ]).catch(async (error) => {
      const health = await retention;
      if (epoch === state.epoch) {
        state.traceRetention = health;
        render();
      }
      throw error;
    });
  if (epoch !== state.epoch) return;
  Object.assign(state, {
    traces,
    traceDelivery,
    traceCredentials,
    traceRetention,
  });
  if (["traces", "developer"].includes(state.page)) {
    const field = document.querySelector('#main input[type="search"]');
    const focused = field && document.activeElement === field;
    const selection = focused
      ? [field.selectionStart, field.selectionEnd]
      : null;
    render();
    if (focused) {
      const next = document.querySelector('#main input[type="search"]');
      next?.focus();
      next?.setSelectionRange(...selection);
    }
  }
}

function traceTable() {
  const items = filtered(
    state.traces.items,
    (r) => `${r.body.workflow} ${r.body.operation || ""} ${r.project} ${r.body.source_kind} ${r.body.source_ref} ${r.body.context?.trace_id || ""} ${r.status} ${r.comparison ? "comparison evaluation " + (r.comparison.split || "") : ""}`,
  );
  const rows = items
    .map(
      (r) =>
        `<tr><td><button class="row-button" data-action="trace-open" data-id="${esc(r.id)}">${esc(r.body.operation || r.body.workflow)}</button><small class="subtext">${r.body.operation ? esc(r.body.workflow) + " · " : ""}${esc(r.project)} · ${esc(short(r.trace_id))}</small></td><td>${esc(r.body.source_kind)}<small class="subtext">${esc(r.body.model || "No model recorded")}</small></td><td>${badge(r.status)} ${badge(r.body.evidence_kind)} ${r.comparison ? badge(r.comparison.split === "test" ? "Test comparison" : r.comparison.split === "dev" ? "Development comparison" : "Provenance unavailable", "warn") : ""}</td><td>${date(r.created_at)}<small class="subtext">Expires ${date(r.expires_at)}</small></td><td>${button(r.status === "pending" && !r.comparison ? "Review trace" : "Open trace", "trace-open", `data-id="${esc(r.id)}"`, "text-button")}</td></tr>`,
    )
    .join("");
  return rows
    ? `<div class="table-wrap"><table><thead><tr><th>Recorded work</th><th>Source</th><th>Review</th><th>Recorded</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
    : empty(
        state.filter ? "No matching traces" : "Bring one useful example",
        state.filter
          ? "Try another operation, workflow or project."
          : "Try a synthetic order with a wrong answer, or record a trace from your application.",
        state.filter
          ? ""
          : button("Try an example", "trace-example", "", "primary"),
        "reviews",
      );
}

function tracesPage() {
  return (
    heading(
      "Trace inbox",
      "Keep useful examples. Decide what your models should learn.",
      button("Record a trace", "trace-record", "", "primary") +
        button("Try an example", "trace-example"),
    ) +
    (["attention", "stopped", "unavailable"].includes(
      state.traceRetention?.state,
    )
      ? '<p class="alert-box" role="status">Automatic trace cleanup needs attention. Check the Retention panel before relying on data expiry.</p>'
      : "") +
    (state.traces.errors?.length
      ? `<p class="alert-box">${state.traces.errors.length} traces failed integrity checks and were excluded. Ask the operator to inspect the store.</p>`
      : "") +
    `<section class="trace-intro"><div><span class="eyebrow">FROM WORK TO TRAINING DATA</span><h2>A recorded answer is a starting point.</h2><p>Review the request and tool results, write the right answer, then build a training and evaluation environment.</p></div><ol><li><strong>Capture</strong><span>Metadata first. Content needs permission.</span></li><li><strong>Review</strong><span>Approve a specific answer and business group.</span></li><li><strong>Build</strong><span>Prepare separate training and test sets.</span></li></ol></section>` +
    `<div class="stats trace-stats">${stat("Needs review", state.traces.items.filter((r) => r.status === "pending" && !r.comparison).length, "Captured, not approved", "reviews")}${stat("Approved", state.traces.items.filter((r) => r.status === "approved" && !r.comparison).length, "Reviewed answers", "evals")}${stat("Metadata only", state.traces.items.filter((r) => r.status === "metadata_only").length, "No request or response content", "data")}</div>` +
    panel(
      "Recorded work",
      `<div class="trace-filter">${filterControl("Filter by operation, workflow or project")}</div><div id="filtered-table">${traceTable()}</div>` +
        (state.traces.next_cursor
          ? button("Load more traces", "trace-more")
          : ""),
      `<div class="button-row">${button("Build environment", "trace-env-plan", "", "primary")}${button("Export examples", "trace-export")}</div>`,
      state.traces.items.length,
    ) +
    traceRetentionPanel() +
    traceDeliverySummary() +
    traceCredentialsPanel() +
    `<p class="method-note">Capture is opt-in per workload or endpoint. Metadata is the default; prompts, replies and tool results need explicit permission. Downloaded copies and backups need their own retention controls.</p>` +
    `<div class="button-row">${button("Capture from code or the CLI", "trace-help", "", "text-button")}${button("Connect services", "trace-linked-help", "", "text-button")}${button("Use OpenTelemetry", "trace-otel-help", "", "text-button")}</div>`
  );
}

function traceRetentionPanel() {
  const r = state.traceRetention;
  if (!r) return "";
  const labels = {
    waiting: "Up to date",
    starting: "Starting",
    checking: "Checking",
    catching_up: "Catching up",
    attention: "Needs attention",
    stopped: "Not running",
    unavailable: "Status unavailable",
  };
  const attention = ["attention", "stopped", "unavailable"].includes(r.state);
  const last = r.last_cleanup;
  const warning =
    r.state === "unavailable"
      ? "Could not verify cleanup status. Check your connection and the operator, then refresh."
      : !r.storage_available
        ? "Cleanup could not read storage. Check the operator before relying on retention."
        : attention
          ? "Automatic cleanup needs attention. Check operator storage and logs, then refresh. Expired records remain ineligible for review and export."
          : "";
  return panel(
    "Retention",
    `<div class="panel-body"><div class="detail-badges">${badge(labels[r.state] || r.state, attention ? "bad" : r.state === "waiting" ? "good" : "warn")}</div><p>Expired requests, replies, tool results, later outcomes and reviewed answers are removed automatically while this operator runs.</p>${r.inbox ? `<div class="retention-facts"><div><small>Waiting for cleanup</small><strong>${r.inbox.due}</strong></div><div><small>Last completed check</small><strong>${last ? esc(timestamp(last.checked_at)) : "Not yet checked"}</strong></div><div><small>Records cleaned in that check</small><strong>${last ? last.removed : "—"}</strong></div></div>` : ""}${warning ? `<p class="alert-box">${esc(warning)}</p>` : ""}<p class="hint">Checks every minute and clears a backlog in small batches. Minimal metadata and audit records remain. Downloaded copies, datasets, models and backups need separate retention controls. Status updates when you refresh.</p></div>`,
    button(
      "Check now",
      "trace-retention-check",
      r.state === "checking" ? "disabled" : "",
    ),
  );
}

function traceDeliverySummary() {
  const d = state.traceDelivery;
  const configured = state.endpoints.filter((e) => e.config.trace).length;
  return `<section class="panel"><div class="panel-body"><h3>Hosted inference capture</h3><p>${configured ? `${configured} endpoint${configured === 1 ? "" : "s"} configured for capture.` : "Enable metadata capture when adding an inference endpoint, or connect your application with the Python SDK."}</p>${d ? `<p class="hint">${d.delivered} delivered · ${d.pending} pending · ${d.failed} failed · ${d.dropped} dropped · ${d.suppressed_content} content captures omitted. Counts cover this operator process since restart. External SDK queues report their own status.</p>${d.failed || d.dropped || d.suppressed_content ? '<p class="alert-box">Some traces or content could not be saved. Application requests continue independently. Check the capture policy, storage and queue before relying on coverage.</p>' : ""}` : ""}</div></section>`;
}

function traceSdkExample(mode = "metadata", capture = null, recover = false) {
  const policySetup = capture
    ? `policy = json.loads(r'''\n${JSON.stringify(capture, null, 2).replaceAll("'", "\\u0027")}\n''')`
    : `# Download the approved capture policy from Add application.
# Replace this filename with <application>-capture.json.
with open("application-capture.json") as policy_file:
    policy = json.load(policy_file)`;
  const workflow =
    mode === "outcomes"
      ? `# Enable Later outcomes in the approved capture policy.
# Persist the request UUID with the business record.
@orders.observe(
    trace_id=lambda order_id, request_id: request_id,
    input=lambda order_id, request_id: f"Can order {order_id} ship?",
    output=lambda answer: answer,
)
def check_order(order_id, request_id):
    return "No, it has a credit hold."  # Synthetic fixture.

# Run the fixture only with a synthetic capture policy.
if policy["evidence_kind"] == "synthetic":
    from datetime import datetime, timezone
    from uuid import uuid4

    request_id = uuid4()
    check_order("SO-1042", request_id)
    # Later, your event handler uses the same request UUID.
    # Persist outcome_id and observed_at with the event before retrying.
    event_id, event_time = uuid4(), datetime.now(timezone.utc)
    orders.outcome(
        trace_id=request_id, outcome_id=event_id,
        signal="shipment-approved", value="failure",
        basis="system_record", observed_at=event_time,
        evidence_ref="synthetic:shipment-event-1042",
        note="Shipment approval was denied because the credit hold remains.",
    )
# For customer data, replace the fixture and connect your approved event handler.`
      : mode === "tools"
        ? `# Select only the fields this workflow needs.
@orders.tool(
    name="erp.get_order",
    description="Read the order's credit status",
    arguments=lambda order_id: {"order_id": order_id},
    result=lambda order: {"credit_hold": order["credit_hold"]},
)
def get_order(order_id):
    return {"credit_hold": True}  # Synthetic fixture; replace with your code.

@orders.observe(
    input=lambda order_id: f"Can order {order_id} ship?",
    output=lambda answer: answer,
)
def check_order(order_id):
    order = get_order(order_id)
    return "No, it has a credit hold." if order["credit_hold"] else "Yes."

# Run the fixture only with a synthetic capture policy.
if policy["evidence_kind"] == "synthetic":
    check_order("SO-1042")
# For customer data, replace the fixture and call from your real workflow.`
        : `@orders.observe()
def check_order():
    return {"ready_to_ship": False, "reason": "credit_hold"}

# Run the fixture only with a synthetic capture policy.
if policy["evidence_kind"] == "synthetic":
    check_order()  # Timing and outcome only.
# For customer data, replace the fixture and call from your real workflow.`;
  return `import json, os
from faraday_compute.telemetry import TraceClient${recover ? ", TraceOutbox" : ""}

${policySetup}

traces = TraceClient(
    os.environ["FARADAY_TRACE_ORIGIN"],
    token_env="FARADAY_TRACE_TOKEN",${
      recover
        ? `
    # Stable private directory on an approved encrypted volume, one per worker.
    outbox=TraceOutbox(
        directory=os.environ["FARADAY_TRACE_OUTBOX"],
        storage_ref=os.environ["FARADAY_TRACE_STORAGE_REF"],
    ),`
        : ""
    }
    # For an approved Cloudflare service-access route, also set:
    # access_client_id_env="FARADAY_ACCESS_CLIENT_ID",
    # access_client_secret_env="FARADAY_ACCESS_CLIENT_SECRET",
)
orders = traces.workload(**policy)

${workflow}

traces.close()  # In a service, close once at process shutdown.
print(traces.stats())`;
}

function traceSdkRecover() {
  return $("#trace-sdk-delivery")?.dataset.recovery === "true";
}

function traceDeliveryChoice(
  mode = "metadata",
  recover = false,
  credential = false,
) {
  return `<section id="trace-sdk-delivery" class="trace-delivery-choice" data-mode="${mode}" data-recovery="${recover}" data-credential="${credential}"><div><span class="eyebrow">DELIVERY</span><h3>${recover ? "Pick up where your service stopped." : "Start without local storage."}</h3><p>${recover ? "Save pending captures before sending. Restart with the same directory and credentials to resume." : "Keep a small queue in memory. Pending captures can be lost when the process exits."}</p></div><div class="button-row" role="group" aria-label="Trace delivery">${button("Memory only", "trace-sdk-delivery", `data-recovery="false" aria-pressed="${!recover}"`, !recover ? "primary" : "secondary")}${button("Recover after restart", "trace-sdk-delivery", `data-recovery="true" aria-pressed="${recover}"`, recover ? "primary" : "secondary")}</div>${recover ? '<div class="trace-delivery-limits"><span><strong>5 minutes</strong> local retention</span><span><strong>128 records</strong> queued</span><span><strong>8 MiB</strong> payload limit</span></div><p class="hint">Set <code>FARADAY_TRACE_OUTBOX</code> to a stable private directory and <code>FARADAY_TRACE_STORAGE_REF</code> to its storage approval reference. The existing parent directory must be on an approved encrypted volume. Exclude this folder from backups. Cleanup runs while the client runs or when it reopens; remote withdrawal cannot erase this local copy.</p>' : '<p class="hint">No local payload files. Capture does not wait for network or disk. Check delivery counters to spot gaps.</p>'}</section>`;
}

function updateTraceSdkDelivery(recover) {
  const panel = $("#trace-sdk-delivery");
  const mode = panel.dataset.mode;
  const credential = panel.dataset.credential === "true";
  panel.outerHTML = traceDeliveryChoice(mode, recover, credential);
  $("#trace-sdk-code").textContent = credential
    ? credentialSdkExample(state.selected.record, recover)
    : traceSdkExample(mode, null, recover);
  $(`#trace-sdk-delivery button[data-recovery="${recover}"]`).focus();
}

function showTraceSdk(mode = "metadata", recover = false) {
  const tools = mode === "tools",
    outcomes = mode === "outcomes";
  showDetail(
    "Connect your application",
    "PYTHON SDK",
    `<div class="trace-setup-steps"><div><span>01</span><strong>Choose a workflow</strong><p>Create application access and download its approved policy.</p></div><div><span>02</span><strong>Wrap your code</strong><p>Sync and async functions use the same decorators.</p></div><div><span>03</span><strong>Review the evidence</strong><p>Check delivery, then review examples in the trace inbox.</p></div></div><div class="button-row trace-sdk-modes" role="group" aria-label="Capture example">${button("Timing only", "trace-help", `data-mode="metadata" aria-pressed="${mode === "metadata"}"`, mode === "metadata" ? "primary" : "secondary")}${button("Requests and tool calls", "trace-help", `data-mode="tools" aria-pressed="${tools}"`, tools ? "primary" : "secondary")}${button("Later outcomes", "trace-help", `data-mode="outcomes" aria-pressed="${outcomes}"`, outcomes ? "primary" : "secondary")}</div><p>${outcomes ? "Keep a request UUID with your business record, then attach the later result. The original capture must permit Later outcomes. This fixture makes no ERP or model request." : tools ? "Choose the input, answer, tool arguments and result fields you need. Selectors run only for fields allowed by the capture policy. This example uses a synthetic order; it makes no ERP or model request." : "Start with timing and outcome. Arguments, replies and exception messages are not inspected."}</p>${traceDeliveryChoice(mode, recover)}<pre class="code" id="trace-sdk-code">${esc(traceSdkExample(mode, null, recover))}</pre>${button("Copy Python example", "trace-copy-sdk", `data-mode="${mode}"`)}<p class="hint">Install from your Faraday Compute checkout with <code>uv pip install .</code>. Set FARADAY_TRACE_ORIGIN and FARADAY_TRACE_TOKEN in your service. Applications behind company sign-in need a separately approved machine-access route. Keep credentials out of frontend code.</p>${outcomes ? '<p class="method-note">Use a stable event UUID and observation time for retries. Delivery is best-effort: the original capture must reach the inbox before its outcome. New evidence does not rewrite an approved answer or its exports. No outcome note is automatically used as a training target.</p>' : ""}${tools ? '<p class="method-note">Tool decorators attach to an active <code>orders.observe()</code> call on the same workload. Keep each tool step sequential and await it before returning. Failed, unfinished, nested or overlapping tool captures omit all content; application calls continue normally. Capturing a result does not approve it for training.</p>' : ""}<details class="trace-sdk-more"><summary>Streams, delivery and local CLI</summary><p>For streams use <code>orders.stream(iterator)</code> or <code>orders.astream(async_iterator)</code>; close interrupted streams. Decorator content selectors do not apply to streams. Use one client per process and close it at shutdown. Delivery is bounded and best-effort; inspect its counters.</p><pre class="code">${esc("faraday trace record trace.json\nfaraday trace list\nfaraday trace show TRACE_ID\nfaraday trace outcome outcome.json\nfaraday trace review TRACE_ID review.json\nfaraday trace export selection.json examples.zip\nfaraday trace purge")}</pre><p class="hint">CLI commands use the configured local operator store. The running operator checks expiry automatically.</p></details>`,
  );
}

function traceToolSteps(calls) {
  if (!calls?.length) return '<p class="hint">No tool calls captured.</p>';
  return `<section class="trace-tool-steps"><h3>Recorded tool steps <span class="muted">· ${calls.length}</span></h3><p class="hint">Selected arguments and returned results, in recorded order.</p>${calls.map((call, index) => `<details class="trace-tool-step" ${calls.length === 1 ? "open" : ""}><summary><span class="trace-tool-number">${index + 1}</span><code>${esc(call.name)}</code><span class="trace-tool-result">Recorded result</span></summary><div class="trace-tool-body"><p>${esc(call.description)}</p><div class="trace-content"><section><h4>Arguments</h4><pre class="code">${esc(json(call.arguments))}</pre></section><section><h4>Result</h4><pre class="code">${esc(json(call.result))}</pre></section></div></div></details>`).join("")}</section>`;
}

function traceComparisonSource(record) {
  const source = record.comparison;
  if (!source) return "";
  const verified = source.state === "evaluation";
  const title = !verified ? "Comparison provenance needs attention" : source.split === "test" ? "Kept out of training: test comparison" : "Kept out of training: development comparison";
  return `<section class="method-note comparison-trace-source"><strong>${esc(title)}</strong><p>${esc(source.reason)}</p>${verified ? button("Open comparison report", "env-report", `data-id="${esc(source.run_id)}"`, "text-button") : ""}<p class="hint">You can inspect or withdraw this capture. Training approval and managed exports are blocked. Existing downloaded copies need separate review.</p></section>`;
}

async function showTrace(id) {
  const r = await api(`/v1/traces/${id}`),
    c = r.body.content;
  state.selected = { type: "trace", record: r };
  const actionable = r.status === "pending";
  const canApprove =
    actionable && !r.comparison && r.body.outcome === "completed" && !r.redactions && c?.input;
  showDetail(
    r.body.operation || r.body.workflow,
    "TRACE REVIEW",
    `<div class="detail-badges">${badge(r.status)} ${badge(r.body.evidence_kind)} ${badge(r.body.outcome)}</div>` +
      kv([
        ["Project", esc(r.project)],
        ["Workflow", esc(r.body.workflow)],
        ["Operation", esc(r.body.operation || "Not recorded")],
        ["Source", esc(r.body.source_kind)],
        ["Reference", esc(r.body.source_ref)],
        ["Code revision", esc(r.body.code_revision || "Not recorded")],
        [
          "Duration",
          r.body.duration_ms == null
            ? "Not recorded"
            : `${r.body.duration_ms} ms`,
        ],
        ["Expires", esc(timestamp(r.expires_at))],
      ]) +
      traceComparisonSource(r) +
      traceLinkCard(r) +
      (c
        ? `<div class="trace-content"><section><h3>Request</h3><pre class="trace-text">${esc(c.input || "Not captured")}</pre></section><section><h3>Recorded answer</h3><pre class="trace-text">${esc(c.output || "Not captured")}</pre></section></div>${traceToolSteps(c.calls)}`
        : `<p class="method-note">${r.status === "metadata_only" ? "Only metadata was recorded. There is no content to review or train on." : "Content is no longer available. Future exports are blocked."}</p>`) +
      (r.redactions
        ? `<p class="alert-box">${r.redactions} common-secret matches were removed. Review the source and submit a sanitized capture before approving an example.</p>`
        : "") +
      (r.review
        ? `<h3>${r.status === "approved" ? "Reviewed answer" : "Review"}</h3>${r.review.expected ? `<pre class="trace-text">${esc(r.review.expected)}</pre>` : ""}<p class="hint">${esc(r.review.actor)} · ${esc(r.review.review_ref)}</p>`
        : "") +
      traceOutcomes(r) +
      (actionable && !canApprove && !r.comparison
        ? '<p class="hint">Approval requires a complete, sanitized capture with request content. You can reject this example or submit a new capture.</p>'
        : "") +
      `<div class="button-row">${canApprove ? button("Write reviewed answer", "trace-review", 'data-decision="approve"', "primary") : ""}${actionable ? button("Reject example", "trace-review", 'data-decision="reject"') : ""}${!["revoked", "expired"].includes(r.status) ? button("Withdraw trace", "trace-impact", `data-id="${r.id}"`, "text-button") : ""}</div>` +
      (r.body.consent
        ? rawDetails(r.body.consent, "Capture permissions")
        : "") +
      (r.export_ids.length
        ? `<h3>Exports containing this trace</h3><p class="hint">Copies already downloaded require separate review or removal.</p><ul>${r.export_ids.map((id) => `<li class="mono">${esc(id)}</li>`).join("")}</ul>`
        : "") +
      button("Where this trace is used", "trace-impact", `data-id="${r.id}"`) +
      rawDetails(r.events, "History"),
  );
}

function recordTrace() {
  const traceId = crypto.randomUUID();
  openForm(
    "Record a trace",
    "Metadata is kept for seven days. Include content only with explicit permission.",
    [
      slugField("workflow", "Workflow", "shipment-review"),
      slugField("project", "Project", "workflow-review"),
      {
        name: "source_kind",
        label: "Source",
        options: ["application", "erp", "code", "inference"],
        required: true,
      },
      {
        name: "source_ref",
        label: "Source reference",
        placeholder: "Request ID or reviewed export reference",
        required: true,
        maxLength: 1000,
      },
      {
        name: "evidence_kind",
        label: "Data origin",
        options: ["synthetic", "customer"],
        required: true,
      },
      {
        name: "capture_content",
        label: "I have permission to store the content fields below",
        type: "checkbox",
      },
      { name: "input", label: "Request", type: "textarea", maxLength: 16000 },
      {
        name: "allow_outcomes",
        label: "Allow later outcomes for this request",
        type: "checkbox",
      },
      {
        name: "output",
        label: "Recorded answer",
        type: "textarea",
        maxLength: 16000,
      },
      {
        name: "calls",
        label: "Recorded tool calls",
        type: "json",
        advanced: true,
        hint: "Optional array of name, description, arguments and result. Up to eight sequential calls.",
      },
      {
        name: "rights_ref",
        label: "Permission reference",
        hint: "Required when storing content. Use an approval record or data agreement.",
        maxLength: 1000,
      },
      {
        name: "approved_by",
        label: "Permission approved by",
        value: state.session?.email || "",
        maxLength: 160,
      },
      {
        name: "redaction_ref",
        label: "Content redaction check",
        placeholder: "How secrets and private fields were removed",
        maxLength: 1000,
      },
      {
        name: "retention_days",
        label: "Keep content for (days)",
        type: "number",
        value: 7,
        min: 1,
        max: 30,
        required: true,
      },
      {
        name: "training",
        label:
          "Permission also covers training and evaluation after human review",
        type: "checkbox",
      },
    ],
    "Record trace",
    async (v) => {
      const content = Object.fromEntries(
        ["input", "output", "calls"]
          .filter((k) => v[k] !== undefined)
          .map((k) => [k, v[k]]),
      );
      if (!v.capture_content && Object.keys(content).length)
        throw new Error(
          "Approve content capture or clear the content fields. Metadata-only capture stores no request or answer.",
        );
      if (
        v.capture_content &&
        (!v.rights_ref ||
          !v.approved_by ||
          !v.redaction_ref ||
          (!Object.keys(content).length && !v.allow_outcomes))
      )
        throw new Error(
          "Select content or later outcomes, and add the permission reference, approver and redaction check.",
        );
      const body = {
        trace_id: traceId,
        workflow: v.workflow,
        project: v.project,
        source_kind: v.source_kind,
        source_ref: v.source_ref,
        evidence_kind: v.evidence_kind,
      };
      if (v.capture_content)
        Object.assign(body, {
          content: Object.keys(content).length ? content : null,
          consent: {
            fields: [
              ...Object.keys(content),
              ...(v.allow_outcomes ? ["outcomes"] : []),
            ],
            retention_days: v.retention_days,
            redaction_ref: v.redaction_ref,
            policy: {
              tenant: state.workspace.tenant,
              project: v.project,
              principals: [v.approved_by],
              approved_by: v.approved_by,
              rights_ref: v.rights_ref,
              allowed_uses: v.training
                ? ["training", "evaluation"]
                : ["reference"],
            },
          },
        });
      const r = await post("/v1/traces", body);
      await refresh();
      await showTrace(r.id);
      notify("Trace recorded. It has not been approved for training.");
    },
  );
  $("#action-form").dataset.traceCapture = "true";
  updateTraceCaptureFields();
}

function updateTraceCaptureFields() {
  const form = $("#action-form"),
    enabled = form.elements.capture_content.checked;
  for (const name of [
    "input",
    "output",
    "calls",
    "allow_outcomes",
    "rights_ref",
    "approved_by",
    "redaction_ref",
    "retention_days",
    "training",
  ]) {
    const input = form.elements.namedItem(name);
    input.disabled = !enabled;
    input.closest("label").hidden = !enabled;
    if (
      ["rights_ref", "approved_by", "redaction_ref", "retention_days"].includes(
        name,
      )
    )
      input.required = enabled;
    if (input.closest("details")) input.closest("details").hidden = !enabled;
  }
}

function reviewTrace(decision) {
  const r = state.selected.record,
    approve = decision === "approve";
  openForm(
    approve ? "Write the reviewed answer" : "Reject this example",
    approve
      ? "Use the source evidence to write the correct answer. The original stays unchanged."
      : "The trace stays in the inbox until its expiry. It cannot enter an export.",
    [
      ...(approve
        ? [
            {
              name: "expected",
              label: "Correct answer",
              type: "textarea",
              required: true,
              maxLength: 16000,
              hint: "Write the answer you want the model to learn. The recorded answer is not pre-approved.",
            },
            {
              name: "group",
              label: "Business-entity group",
              required: true,
              maxLength: 200,
              placeholder: "order-SO-1042",
              hint: "Use the same group for related records so they stay in one train/test split.",
            },
            {
              name: "metric",
              label: "Compare answers by",
              options: [
                { value: "exact_match", label: "Exact text" },
                { value: "json_match", label: "JSON structure" },
              ],
              required: true,
            },
          ]
        : []),
      {
        name: "review_ref",
        label: "Review reference",
        required: true,
        maxLength: 1000,
        placeholder: "Review note or source evidence",
      },
      {
        name: "confirm",
        label: approve
          ? "I checked the answer, tool results and any later outcomes"
          : "This example should not be used",
        type: "checkbox",
        required: true,
      },
    ],
    approve ? "Approve example" : "Reject example",
    async (v) => {
      delete v.confirm;
      await post(`/v1/traces/${r.id}/review`, {
        ...v,
        digest: r.digest,
        outcomes_digest: r.outcomes.digest,
        decision,
      });
      await refresh();
      await showTrace(r.id);
      notify(approve ? "Reviewed answer saved." : "Example rejected.");
    },
  );
}

async function showTraceImpact(id) {
  const r = await api(`/v1/traces/${id}`);
  let impact;
  try {
    impact = await api(`/v1/traces/${id}/impact`);
  } catch (error) {
    state.selected = { type: "trace", record: r };
    showDetail(
      "Review source permission",
      "Inventory unavailable",
      `<p class="alert-box">Affected work could not be listed. ${esc(error.message)}</p><p>You can still withdraw this trace. New linked use will be blocked; inspect existing work and copies separately.</p><div class="detail-actions">${button("Back to trace", "trace-open", `data-id="${r.id}"`)}${!["revoked", "expired"].includes(r.status) ? button("Withdraw trace", "trace-revoke", "", "danger") : ""}${button("Retry inventory", "trace-impact", `data-id="${r.id}"`)}</div>`,
    );
    return;
  }
  state.selected = { type: "trace", record: r };
  const rows = (items, action, detail) =>
    items.length
      ? items
          .map(
            (item) =>
              `<div class="file-row source-impact-row"><div><strong>${esc(item.name)}</strong><small>${esc(detail(item))}</small></div>${button("Open", action, `data-id="${esc(item.id)}"`, "text-button")}</div>`,
          )
          .join("")
      : '<p class="muted">None found in this inventory.</p>';
  showDetail(
    "Where this trace is used",
    "Source permissions",
    `${badge(r.status)}<p>${impact.source_usable ? "Withdrawing this trace will block new use of the linked work below." : "This trace is not eligible for new managed use."}</p><div class="env-splits"><span><strong>${impact.environments.length}</strong> environments</span><span><strong>${impact.learning_drafts.length}</strong> learning drafts</span><span><strong>${impact.job_plans.length}</strong> job plans</span></div>${impact.truncated || impact.errors.length ? '<p class="alert-box">This inventory is incomplete. Some records could not be inspected or exceed the listing limit. Ask the operator to review storage.</p>' : ""}<h3>Workflow environments</h3>${rows(impact.environments, "env-open", (item) => (item.source_eligibility.usable ? "Current source approval" : "Source use blocked"))}<h3>Learning drafts</h3>${rows(impact.learning_drafts, "training-draft-open", (item) => `Revision ${item.revision}`)}<h3>Compute job plans</h3>${rows(impact.job_plans, "plan", (item) => `${labelStatus(item.status)}${item.requires_run_review ? " · inspect running work and outputs" : " · next approval and submission will check source permission"}`)}<p class="method-note">${esc(impact.boundary)}</p>${impact.export_ids.length ? `<details><summary>${impact.export_ids.length} export receipts</summary>${impact.export_ids.map((key) => `<p class="mono">${esc(key)}</p>`).join("")}<p class="hint">A receipt does not prove that a download completed or that an external copy was removed.</p></details>` : ""}<div class="detail-actions">${button("Back to trace", "trace-open", `data-id="${r.id}"`)}${!["revoked", "expired"].includes(r.status) ? button("Withdraw trace", "trace-revoke", "", "danger") : ""}${button("Refresh inventory", "trace-impact", `data-id="${r.id}"`, "text-button")}</div><p class="hint">Checked ${esc(timestamp(impact.checked_at))}. This is the current managed inventory, not a complete history of external copies.</p>`,
  );
}

function revokeTrace() {
  const r = state.selected.record;
  openForm(
    "Withdraw captured content",
    "This removes the inbox content and review, and blocks new downloads, benchmarks and managed training linked to this trace. Already-authorized work, external copies, models and backups need separate review.",
    [
      {
        name: "reason",
        label: "Reason",
        options: [
          { value: "consent_withdrawn", label: "Permission withdrawn" },
          { value: "not_useful", label: "No longer needed" },
          { value: "incorrect_capture", label: "Captured incorrectly" },
        ],
        required: true,
      },
      {
        name: "confirm",
        label: "Remove the stored content and block new linked use",
        type: "checkbox",
        required: true,
      },
    ],
    "Withdraw content",
    async (v) => {
      await post(`/v1/traces/${r.id}/revoke`, {
        digest: r.digest,
        reason: v.reason,
      });
      await refresh();
      await showTrace(r.id);
      notify(
        "Content withdrawn. New linked use is blocked; review existing work and copies.",
      );
    },
    { danger: true },
  );
}

function approvedTraceExamples() {
  return state.traces.items.filter(
    (r) =>
      r.status === "approved" && !r.comparison &&
      ["training", "evaluation"].every((use) =>
        r.body.consent?.policy.allowed_uses.includes(use),
      ),
  );
}

function planTraceEnvironment(previous = {}) {
  const approved = approvedTraceExamples();
  if (!approved.length) {
    notify("Approve an example with training and evaluation permission first.");
    $("#detail-dialog").close();
    navigate("traces");
    return;
  }
  const grouped = new Map();
  for (const record of approved) {
    const key = json([
      record.body.workflow,
      record.body.evidence_kind,
      record.body.consent.policy,
    ]);
    if (!grouped.has(key)) grouped.set(key, []);
    grouped.get(key).push(record);
  }
  const groups = [...grouped.values()];
  const initial = Math.max(
    0,
    groups.findIndex((group) =>
      group.some((record) => previous.trace_ids?.includes(record.id)),
    ),
  );
  const suggested = (index) =>
    `${groups[index][0].body.workflow.slice(0, 51)}-environment`;
  let suggestedName = suggested(initial);
  const choices = (index, selected) => ({
    name: "trace_ids",
    label: "Reviewed examples · up to 100",
    type: "choices",
    value: selected || groups[index].slice(0, 100).map((record) => record.id),
    options: groups[index].map((record) => ({
      value: record.id,
      label: `${short(record.trace_id)} · ${record.body.source_kind} · ${timestamp(record.created_at)}`,
    })),
  });
  const epoch = state.epoch;
  openForm(
    "Build a workflow environment",
    "Start with reviewed examples already in this workspace. Preview the split before creating a separate training and evaluation package.",
    [
      slugField("name", "Environment name", previous.name || suggestedName),
      choices(initial, previous.trace_ids),
    ],
    "Preview environment",
    async (value) => {
      if (!value.trace_ids.length || value.trace_ids.length > 100)
        throw new Error("Select between 1 and 100 reviewed examples.");
      const plan = await post("/v1/traces/environment-plan", {
        name: value.name,
        trace_ids: value.trace_ids,
      });
      if (epoch !== state.epoch) return;
      state.traceEnvironmentPreview = { plan, epoch, started: false };
      showTraceEnvironmentPlan(plan);
    },
    {
      extra: `<label>Reviewed workflow<select id="trace-env-workflow">${groups.map((records, index) => `<option value="${index}" ${index === initial ? "selected" : ""}>${esc(records[0].body.workflow)} · ${esc(records[0].project)} · ${records.length} reviewed · ${esc(records[0].body.consent.policy.rights_ref.slice(0, 80))}</option>`).join("")}</select></label><p class="hint">Workflows with different permissions stay separate. Up to 100 loaded examples from this workflow are selected. Adjust them below. More examples can be loaded from the Trace inbox.</p>`,
    },
  );
  $("#trace-env-workflow").addEventListener("change", (event) => {
    const index = Number(event.target.value);
    const name = $('#action-form input[name="name"]');
    if (name.value === suggestedName) name.value = suggested(index);
    suggestedName = suggested(index);
    $("#action-form fieldset").outerHTML = field(choices(index));
  });
}

function showTraceEnvironmentPlan(plan) {
  const labels = { train: "Training", dev: "Development", test: "Test" };
  showDetail(
    plan.selection.name,
    "Environment preview",
    `<div class="button-row">${badge(plan.evidence_kind)}<span id="trace-env-state">${badge(plan.ready ? "Ready to build" : "More groups needed", plan.ready ? "good" : "warn")}</span></div><p>${plan.task_count} reviewed example${plan.task_count === 1 ? "" : "s"}. Examples from the same business group stay together. This preview creates no files and makes no model calls.</p><div class="trace-build-splits">${Object.entries(
      labels,
    )
      .map(
        ([split, label]) =>
          `<div><small>${label}</small><strong>${plan.counts[split]}</strong><span>${plan.group_counts[split]} business group${plan.group_counts[split] === 1 ? "" : "s"}</span></div>`,
      )
      .join(
        "",
      )}</div><p class="hint">Review sample size and workflow coverage before trusting a score. Keep the same business groups across versions.</p>${plan.blockers.length ? `<div class="alert-box" role="status">${plan.blockers.map((message) => `<p>${esc(message)}</p>`).join("")}<p>Add more reviewed work. Repeating a group or moving test cases into training does not fix coverage.</p></div>` : ""}<div class="detail-section"><h3>Permissions carried forward</h3>${kv(
      [
        ["Project", esc(plan.policy.project)],
        ["Approved by", esc(plan.policy.approved_by)],
        ["Approval reference", esc(plan.policy.rights_ref)],
        [
          "Permitted people or services",
          esc(plan.policy.principals.join(", ")),
        ],
        ["Source eligibility ends", esc(timestamp(plan.source_expires_at))],
        [
          "Recorded tools",
          esc(plan.tool_names.join(", ") || "Answer-only examples"),
        ],
      ],
    )}<p class="hint">These are recorded data-use approvals, not per-person access controls.</p></div><div class="detail-section"><h3>A separate copy in this workspace</h3><p>The environment contains reviewed inputs, tool results, answers and source history. Withdrawing or expiring a trace stops new builds; it does not remove existing environments, exports or trained models.</p>${plan.ready ? '<label class="check-label"><input id="trace-env-copy" type="checkbox" />I will manage retention for this environment and its exports.</label>' : ""}<div class="button-row">${button("Edit selection", "trace-env-edit")}${plan.ready ? button("Build environment", "trace-env-build", "disabled", "primary") : ""}</div><div id="trace-env-build-result" aria-live="polite"></div><p class="hint">No cloud connection is needed. Compare models or draft SFT/RL training after the package is ready.</p></div>`,
  );
  $("#trace-env-copy")?.addEventListener("change", (event) => {
    $('[data-action="trace-env-build"]').disabled = !event.target.checked;
  });
}

async function buildTraceEnvironment(buttonElement) {
  const preview = state.traceEnvironmentPreview;
  if (!preview || preview.started || preview.epoch !== state.epoch)
    throw new Error("Preview the current examples before building.");
  if (!$("#trace-env-copy")?.checked)
    throw new Error("Acknowledge the environment's separate retention first.");
  preview.started = true;
  $("#trace-env-state").innerHTML = badge("Building", "warn");
  buttonElement.disabled = true;
  $('[data-action="trace-env-edit"]').disabled = true;
  $("#trace-env-copy").disabled = true;
  $("#trace-env-build-result").innerHTML =
    "<p>Building the reviewed environment…</p>";
  try {
    const environment = await post("/v1/traces/environments", {
      ...preview.plan.selection,
      approved_plan: preview.plan.digest,
      acknowledge_copy: true,
    });
    if (preview.epoch !== state.epoch) return;
    await refresh();
    if (preview.epoch !== state.epoch) return;
    state.traceEnvironmentPreview = null;
    navigate("environments");
    await inspectEnvironment(environment.id);
    notify(
      "Environment ready. Compare models or draft workflow training next.",
    );
  } catch (error) {
    if (
      preview === state.traceEnvironmentPreview &&
      $("#trace-env-build-result")
    ) {
      $("#trace-env-state").innerHTML = badge("Check build status", "warn");
      $('[data-action="trace-env-edit"]').remove();
      buttonElement.outerHTML = button(
        "Preview again",
        "trace-env-edit",
        "",
        "primary",
      );
      $("#trace-env-build-result").innerHTML =
        `<p class="alert-box">${esc(error.message)}</p><div class="button-row">${button("Check for built environment", "env-open", `data-id="${preview.plan.environment_id}"`)}</div><p class="hint">A response can fail after a package is saved. Check first; previewing and building the same selection again reuses the same package.</p>`;
    }
    throw error;
  }
}

function exportTraces() {
  const approved = approvedTraceExamples();
  if (!approved.length)
    return notify(
      "Approve an example with training and evaluation permission first.",
    );
  openForm(
    "Export reviewed examples",
    "Select one workflow with the same data-use permissions. Only approved, unexpired records permitted for training and evaluation can be exported.",
    [
      slugField("name", "Environment name", "reviewed-workflow"),
      {
        name: "trace_ids",
        label: "Approved examples",
        type: "choices",
        options: approved.map((r) => ({
          value: r.id,
          label: `${r.body.workflow} · ${r.project} · ${short(r.trace_id)}`,
        })),
      },
      {
        name: "confirm",
        label: "I will manage retention for this downloaded copy",
        type: "checkbox",
        required: true,
      },
    ],
    "Download examples",
    async (v) => {
      if (!v.trace_ids.length)
        throw new Error("Select at least one approved example.");
      const bundle = await post("/v1/traces/exports", {
        name: v.name,
        trace_ids: v.trace_ids,
      });
      saveBlob(
        await api(`/v1/traces/exports/${bundle.id}`, { blob: true }),
        `traces-${bundle.id}.zip`,
      );
      notify(
        "Examples downloaded. Unzip and run: faraday env build environment.json tasks.jsonl",
      );
    },
    {
      extra:
        '<p class="method-note">The export includes reviewed tasks and permission records. Environment build still needs enough independent groups to create training, development and test sets.</p>',
    },
  );
}

async function traceAction(action, b) {
  if (!requireConnection()) return;
  if (action === "trace-related") return showTraceRelated(b.dataset.id);
  if (action === "trace-linked-help") return showTraceLinkedGuide();
  if (action.startsWith("trace-otel-")) return traceOtelAction(action, b);
  if (action === "trace-copy-linked") {
    await navigator.clipboard.writeText(traceLinkedExample());
    return notify("Linked example copied");
  }
  if (action === "trace-linked-access") {
    $("#detail-dialog").close();
    return newTraceCredential();
  }
  if (action === "trace-env-plan") return planTraceEnvironment();
  if (action === "trace-env-edit")
    return planTraceEnvironment(state.traceEnvironmentPreview?.plan.selection);
  if (action === "trace-env-build") return buildTraceEnvironment(b);
  if (action.startsWith("trace-key-")) return traceCredentialAction(action, b);
  if (action === "trace-retention-check") {
    b.disabled = true;
    try {
      const result = await post("/v1/traces/retention/check");
      notify(
        `${result.removed} expired records cleaned up. ${result.remaining ? `${result.remaining} still waiting.` : "No expired content waiting."}`,
      );
    } finally {
      await refreshTraceData().catch(() =>
        notify("Cleanup status could not refresh.", true),
      );
      b.disabled = false;
    }
  }
  if (action === "trace-open") await showTrace(b.dataset.id);
  if (action === "trace-record") recordTrace();
  if (action === "trace-review") reviewTrace(b.dataset.decision);
  if (action === "trace-outcome") recordTraceOutcome(b.dataset.id);
  if (action === "trace-impact") return showTraceImpact(b.dataset.id);
  if (action === "trace-revoke") revokeTrace();
  if (action === "trace-export") exportTraces();
  if (action === "trace-example") {
    b.disabled = true;
    try {
      const r = await post("/v1/traces/example");
      await refresh();
      await showTrace(r.id);
    } finally {
      b.disabled = false;
    }
  }
  if (action === "trace-more" && state.traces.next_cursor) {
    b.disabled = true;
    try {
      const next = await api(`/v1/traces?after=${state.traces.next_cursor}`);
      const items = new Map(
        [...state.traces.items, ...next.items].map((r) => [r.id, r]),
      );
      state.traces = {
        items: [...items.values()],
        next_cursor: next.next_cursor,
      };
      render();
    } finally {
      b.disabled = false;
    }
  }
  if (action === "trace-help")
    showTraceSdk(
      b.dataset.mode || "metadata",
      b.dataset.mode ? traceSdkRecover() : false,
    );
  if (action === "trace-sdk-delivery")
    updateTraceSdkDelivery(b.dataset.recovery === "true");
  if (action === "trace-copy-sdk") {
    await navigator.clipboard.writeText(
      traceSdkExample(b.dataset.mode || "metadata", null, traceSdkRecover()),
    );
    notify("Python example copied");
  }
}
