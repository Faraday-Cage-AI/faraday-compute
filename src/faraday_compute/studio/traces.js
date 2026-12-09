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
    (r) => `${r.body.workflow} ${r.project} ${r.body.source_kind} ${r.status}`,
  );
  const rows = items
    .map(
      (r) =>
        `<tr><td><button class="row-button" data-action="trace-open" data-id="${esc(r.id)}">${esc(r.body.workflow)}</button><small class="subtext">${esc(r.project)} · ${esc(short(r.trace_id))}</small></td><td>${esc(r.body.source_kind)}<small class="subtext">${esc(r.body.model || "No model recorded")}</small></td><td>${badge(r.status)} ${badge(r.body.evidence_kind)}</td><td>${date(r.created_at)}<small class="subtext">Expires ${date(r.expires_at)}</small></td><td>${button(r.status === "pending" ? "Review trace" : "Open trace", "trace-open", `data-id="${esc(r.id)}"`, "text-button")}</td></tr>`,
    )
    .join("");
  return rows
    ? `<div class="table-wrap"><table><thead><tr><th>Workflow</th><th>Source</th><th>Review</th><th>Recorded</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
    : empty(
        state.filter ? "No matching traces" : "Bring one useful example",
        state.filter
          ? "Try another workflow, project or status."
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
    `<section class="trace-intro"><div><span class="eyebrow">FROM WORK TO TRAINING DATA</span><h2>A recorded answer is a starting point.</h2><p>Review the request and tool results, write the right answer, then export the approved examples.</p></div><ol><li><strong>Capture</strong><span>Metadata first. Content needs permission.</span></li><li><strong>Review</strong><span>Approve a specific answer and business group.</span></li><li><strong>Export</strong><span>Prepare separate training and test sets.</span></li></ol></section>` +
    `<div class="stats trace-stats">${stat("Needs review", state.traces.items.filter((r) => r.status === "pending").length, "Captured, not approved", "reviews")}${stat("Approved", state.traces.items.filter((r) => r.status === "approved").length, "Reviewed answers", "evals")}${stat("Metadata only", state.traces.items.filter((r) => r.status === "metadata_only").length, "No request or response content", "data")}</div>` +
    panel(
      "Recorded work",
      `<div class="trace-filter">${filterControl("Filter by workflow, project or status")}</div><div id="filtered-table">${traceTable()}</div>` +
        (state.traces.next_cursor
          ? button("Load more traces", "trace-more")
          : ""),
      button("Export reviewed examples", "trace-export"),
      state.traces.items.length,
    ) +
    traceRetentionPanel() +
    traceDeliverySummary() +
    traceCredentialsPanel() +
    `<p class="method-note">Capture is opt-in per workload or endpoint. Metadata is the default; prompts, replies and tool results need explicit permission. Downloaded copies and backups need their own retention controls.</p>` +
    button("Capture from code or the CLI", "trace-help", "", "text-button")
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
    `<div class="panel-body"><div class="detail-badges">${badge(labels[r.state] || r.state, attention ? "bad" : r.state === "waiting" ? "good" : "warn")}</div><p>Expired requests, replies, tool results and reviewed answers are removed automatically while this operator runs.</p>${r.inbox ? `<div class="retention-facts"><div><small>Waiting for cleanup</small><strong>${r.inbox.due}</strong></div><div><small>Last completed check</small><strong>${last ? esc(timestamp(last.checked_at)) : "Not yet checked"}</strong></div><div><small>Records cleaned in that check</small><strong>${last ? last.removed : "—"}</strong></div></div>` : ""}${warning ? `<p class="alert-box">${esc(warning)}</p>` : ""}<p class="hint">Checks every minute and clears a backlog in small batches. Minimal metadata and audit records remain. Downloaded copies, datasets, models and backups need separate retention controls. Status updates when you refresh.</p></div>`,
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

function traceSdkExample() {
  return `import json, os
from faraday_compute.telemetry import TraceClient

# Create application access and download its approved capture policy.
# Replace this filename with the downloaded <application>-capture.json.
with open("application-capture.json") as policy_file:
    policy = json.load(policy_file)

with TraceClient(os.environ["FARADAY_TRACE_ORIGIN"],
                 token_env="FARADAY_TRACE_TOKEN") as traces:
    orders = traces.workload(**policy)

    @orders.observe()
    def check_order():
        return {"ready_to_ship": False, "reason": "credit_hold"}

    check_order()  # Records timing and outcome. No content captured.
    traces.flush()
    print(traces.stats())`;
}

async function showTrace(id) {
  const r = await api(`/v1/traces/${id}`),
    c = r.body.content;
  state.selected = { type: "trace", record: r };
  const actionable = r.status === "pending";
  const canApprove =
    actionable && r.body.outcome === "completed" && !r.redactions && c?.input;
  showDetail(
    r.body.workflow,
    "TRACE REVIEW",
    `<div class="detail-badges">${badge(r.status)} ${badge(r.body.evidence_kind)} ${badge(r.body.outcome)}</div>` +
      kv([
        ["Project", esc(r.project)],
        ["Source", esc(r.body.source_kind)],
        ["Reference", esc(r.body.source_ref)],
        ["Expires", esc(timestamp(r.expires_at))],
      ]) +
      (c
        ? `<div class="trace-content"><section><h3>Request</h3><pre class="trace-text">${esc(c.input || "Not captured")}</pre></section><section><h3>Recorded answer</h3><pre class="trace-text">${esc(c.output || "Not captured")}</pre></section></div>${c.calls?.length ? rawDetails(c.calls, "Recorded tool calls and results") : '<p class="hint">No tool calls captured.</p>'}`
        : `<p class="method-note">${r.status === "metadata_only" ? "Only metadata was recorded. There is no content to review or train on." : "Content is no longer available. Future exports are blocked."}</p>`) +
      (r.redactions
        ? `<p class="alert-box">${r.redactions} common-secret matches were removed. Review the source and submit a sanitized capture before approving an example.</p>`
        : "") +
      (r.review
        ? `<h3>${r.status === "approved" ? "Reviewed answer" : "Review"}</h3>${r.review.expected ? `<pre class="trace-text">${esc(r.review.expected)}</pre>` : ""}<p class="hint">${esc(r.review.actor)} · ${esc(r.review.review_ref)}</p>`
        : "") +
      (actionable && !canApprove
        ? '<p class="hint">Approval requires a complete, sanitized capture with request content. You can reject this example or submit a new capture.</p>'
        : "") +
      `<div class="button-row">${canApprove ? button("Write reviewed answer", "trace-review", 'data-decision="approve"', "primary") : ""}${actionable ? button("Reject example", "trace-review", 'data-decision="reject"') : ""}${!["revoked", "expired"].includes(r.status) ? button("Withdraw trace", "trace-revoke", "", "text-button") : ""}</div>` +
      (r.body.consent
        ? rawDetails(r.body.consent, "Capture permissions")
        : "") +
      (r.export_ids.length
        ? `<h3>Exports containing this trace</h3><p class="hint">Copies already downloaded require separate review or removal.</p><ul>${r.export_ids.map((id) => `<li class="mono">${esc(id)}</li>`).join("")}</ul>`
        : "") +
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
          !Object.keys(content).length)
      )
        throw new Error(
          "Add content, its permission reference, approver and redaction check.",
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
          content,
          consent: {
            fields: Object.keys(content),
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
          ? "I checked the answer and recorded tool results"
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
        decision,
      });
      await refresh();
      await showTrace(r.id);
      notify(approve ? "Reviewed answer saved." : "Example rejected.");
    },
  );
}

function revokeTrace() {
  const r = state.selected.record;
  openForm(
    "Withdraw captured content",
    "This removes this inbox's content and review, and blocks future exports. Downloaded copies, datasets, models and backups require separate handling.",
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
        label: "Remove the stored content and block future exports",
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
      notify("Content withdrawn. Check any downloaded copies.");
    },
    { danger: true },
  );
}

function exportTraces() {
  const approved = state.traces.items.filter(
    (r) =>
      r.status === "approved" &&
      ["training", "evaluation"].every((use) =>
        r.body.consent?.policy.allowed_uses.includes(use),
      ),
  );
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
    showDetail(
      "Capture from your application",
      "DEVELOPER TOOLS",
      `<p>Wrap a Python function to capture timing and outcome in the background. Async functions use the same decorator. Content stays off until a workload has an explicit field-level policy.</p><pre class="code">${esc(traceSdkExample())}</pre>${button("Copy Python example", "trace-copy-sdk")}<p class="hint">Use Add application to create a scoped credential and download its capture policy. Set FARADAY_TRACE_ORIGIN and FARADAY_TRACE_TOKEN in the service environment. Company-protected URLs also need an approved machine-access route. Never put credentials in frontend code.</p><p>For streams use <code>orders.stream(iterator)</code> or <code>orders.astream(async_iterator)</code>. Close interrupted streams. Create one client per application process and close it at shutdown. Delivery is bounded and best-effort; inspect its counters.</p><h3>Local operator CLI</h3><pre class="code">${esc("faraday trace record trace.json\nfaraday trace list\nfaraday trace show TRACE_ID\nfaraday trace review TRACE_ID review.json\nfaraday trace export selection.json examples.zip\nfaraday trace purge")}</pre><p class="hint">CLI commands use the configured local operator store. The running operator checks expiry automatically; use Retention above to inspect its status.</p>`,
    );
  if (action === "trace-copy-sdk") {
    await navigator.clipboard.writeText(traceSdkExample());
    notify("Python example copied");
  }
}
