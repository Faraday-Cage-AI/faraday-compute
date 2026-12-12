"use strict";

function sourcePermissionNote(status) {
  if (!status) return "";
  const blocked = !status.usable;
  const title = blocked
    ? "Source permission needs attention"
    : status.state === "eligible"
      ? "Source permissions checked"
      : "Independent import";
  const affected = (status.traces || []).filter((t) => t.state !== "approved");
  return `<div class="${blocked ? "alert-box" : "method-note"}" data-source-state="${esc(status.state)}"><strong>${title}</strong><p>${esc(status.reason)}</p>${status.expires_at ? `<p class="hint">Earliest source expiry: ${esc(timestamp(status.expires_at))}. Checked again before new use.</p>` : ""}${affected
    .slice(0, 3)
    .map((t) =>
      button(
        "Review source trace",
        "trace-impact",
        `data-id="${esc(t.id)}"`,
        "text-button",
      ),
    )
    .join(
      "",
    )}${affected.length > 3 ? `<p class="hint">${affected.length} source traces need attention.</p>` : ""}</div>`;
}

function sourceUseDisabled(status) {
  return status && !status.usable
    ? 'disabled title="Review source permissions before using this copy"'
    : "";
}

function environmentProtocol(protocol) {
  return protocol === "native_tools" ? "Native tool calls" : "JSON actions";
}

function environmentContracts(plan) {
  if (!plan.model_contracts) return "";
  return `<details><summary>Models and templates</summary>${Object.entries(
    plan.model_contracts,
  )
    .map(
      ([name, c]) =>
        `<div class="file-row env-contract"><div><strong>${esc(name)} · ${esc(c.model_revision)}</strong><small>${esc(c.chat_template_ref || "Template not recorded")}</small>${c.chat_template_sha256 ? `<code>${esc(c.chat_template_sha256)}</code>` : ""}</div></div>`,
    )
    .join(
      "",
    )}<p class="hint">${esc(plan.template_evidence)} Keep the same template, protocol and generation settings when comparing a base model with a trained model.</p></details>`;
}

function comparisonWorkerCard(worker, compact = false) {
  if (!state.workspace && (state.checkingSession || state.connectionIssue))
    return '<p class="method-note">Comparison status will load when the workspace reconnects.</p>';
  if (!connected()) return '<p class="method-note">Connect to see comparison availability.</p>';
  const available = worker?.running && !worker.last_error;
  const accepting = available && worker.accepting;
  const status = !available ? "unavailable" : accepting ? "ready" : "full";
  const title = !available ? "Comparisons are unavailable" : accepting ? "Ready for comparisons" : "Comparison queue is full";
  const detail = !available ? "Existing reports are still available. Ask the operator to restore the worker, then refresh." :
    `${worker.active - worker.queued} in progress · ${worker.queued} waiting · ${worker.available_slots} of ${worker.max_active} slots available`;
  return `<section class="comparison-readiness ${available ? "" : "needs-attention"}" data-worker-state="${status}"><div><strong>${title}</strong><p>${esc(detail)}</p><small>Checked ${worker?.checked_at ? esc(timestamp(worker.checked_at)) : "status unavailable"}. One comparison runs at a time. Availability can change.</small></div>${compact ? "" : button("Refresh status", "env-worker-refresh", "", "text-button")}</section>`;
}

function comparisonIssues(issues = [], title = "What needs attention") {
  if (!Array.isArray(issues)) return "";
  return issues.length ? `<div class="comparison-issues" role="note"><h3>${esc(title)}</h3>${issues.map((i) => `<div><strong>${i.endpoint || i.budget ? `${esc(i.endpoint || i.budget)} · ` : ""}${esc(i.message)}</strong><p>${esc(i.next_step)}</p></div>`).join("")}</div>` : "";
}

async function refreshEnvironmentWorker() {
  const epoch = state.epoch;
  const worker = await api("/v1/environments/worker").catch(() => null);
  if (state.epoch !== epoch || !connected()) return;
  state.environmentWorker = worker;
  if (state.page === "environments") render();
}

function environmentsPage() {
  const items = state.environments.items, view = state.consoleLists.environments;
  const comparisons = view.tab === "comparisons";
  const actions = comparisons ? button(`${icon("plus")} New comparison`, "console-compare", "", "primary")
    : `<details class="console-menu"><summary>Import</summary><div>${button("Import JSONL", "env-import")}${button("Try an example", "env-example")}${button("Get example JSONL", "env-template")}</div></details>` +
      button(`${icon("plus")} Use reviewed traces`, "trace-env-plan", "", "primary");
  const filters = comparisons
    ? consoleSelect("status", "Filter by comparison status", [["", "All statuses"], ["active", "Active"], ["finished", "Finished"]], view.status)
    : consoleSelect("origin", "Filter by data origin", [["", "All data"], ["customer", "Company data"], ["synthetic", "Synthetic examples"]], view.origin);
  return consoleHeader("Environment views", [["environments", "Environments", items.length], ["comparisons", "Comparisons", state.environmentReports.length]], view.tab, actions) +
    (state.environments.errors.length ? '<p class="alert-box">Some environments failed integrity checks and are unavailable.</p>' : "") +
    (state.environments.truncated ? '<p class="hint">Showing the first 200 packages. Use the CLI to inspect more versions.</p>' : "") +
    `<div class="run-toolbar">${filterControl(comparisons ? "Search comparisons" : "Search environments")}${filters}</div><div class="panel" id="filtered-table">${comparisons ? consoleWorkflowTable() : environmentTable(matchingEnvironments())}</div><div class="run-summary" id="console-list-summary" role="status">${consoleEnvironmentSummary()}</div>` +
    `<details class="env-help"><summary>Import help and runner status</summary><div class="button-row">${button("Get example JSONL", "env-template", "", "text-button")}${button("CLI commands", "env-cli", "", "text-button")}</div><p>Tools use recorded results. Unrecorded actions are coverage gaps; live systems are not called.</p>${comparisonWorkerCard(state.environmentWorker)}</details>`;
}

function environmentReportList(reports) {
  return `<div class="table-wrap"><table class="console-record-table"><thead><tr><th>Environment</th><th>Status</th><th>Models</th><th>Responses</th><th>Created</th></tr></thead><tbody>${reports.map(r => `<tr><td><button class="row-button" data-action="env-report" data-id="${esc(r.id)}">${esc(environmentName(r.plan.environment_id))}</button><small>${esc(r.plan.spec.split)} · ${esc(short(r.id))}</small></td><td data-label="Status">${badge(comparisonState(r))}<small>${badge(r.plan.evidence_kind)}</small></td><td data-label="Models">${esc(r.plan.spec.models.join(" · "))}</td><td data-label="Responses">${r.responses_received} / up to ${r.plan.maximum_model_requests}</td><td data-label="Created">${esc(date(r.created_at))}</td></tr>`).join("")}</tbody></table></div>`;
}

async function inspectEnvironment(id) {
  const epoch = state.epoch;
  showDetail("Workflow environment", "Loading saved work", '<div id="environment-opening" role="status">Loading this data version and its saved work…</div>');
  const opening = $("#environment-opening");
  const [detail, saved] = await Promise.allSettled([
    api(`/v1/environments/${id}`), api(`/v1/environments/${id}/activity`),
  ]);
  if (state.epoch !== epoch || $("#environment-opening") !== opening || !$("#detail-dialog").open) return;
  if (detail.status === "rejected") {
    showDetail("Workflow unavailable", "Try again", `<p class="alert-box">This data version could not be loaded. Refresh to check its availability.</p>${button("Try again", "env-open", `data-id="${esc(id)}"`)}`);
    return;
  }
  const e = detail.value;
  const activity = saved.status === "fulfilled" ? saved.value : null;
  state.selected = { type: "artifact", kind: "environments", id, record: e };
  const disabled = sourceUseDisabled(e.source_eligibility);
  const info = [
    ["Training", `${e.counts.train} tasks · ${e.group_counts.train} groups`],
    ["Development", `${e.counts.dev} tasks · ${e.group_counts.dev} groups`],
    ["Test", `${e.counts.test} tasks · ${e.group_counts.test} groups`],
    ["Tools", esc(e.tool_names.join(", ") || "No tools")],
    ["Reward", "All recorded actions completed + reviewed answer matched"],
    ["Answer metric", esc(labelStatus(e.metric))],
  ];
  showDetail(
    e.spec.name,
    "Workflow environment",
    `<div class="button-row">${badge(e.evidence_kind)}${badge("Group-separated")}</div>${environmentWorkflow(e, activity)}<div class="detail-actions">${button("Evaluation rules", "env-rules-open", `data-id="${id}" ${disabled}`, "text-button")}</div><details><summary>Data, tools and training files</summary>${sourcePermissionNote(e.source_eligibility)}${kv(info)}<div class="detail-actions">${button("Compare models", "env-compare", `data-id="${id}" ${disabled}`, "primary")}${button("Check recorded paths", "env-verify", `data-id="${id}" ${disabled}`)}</div><div id="environment-output" aria-live="polite"></div><div class="detail-section"><h3>Train on this workflow</h3><p class="muted">Start by teaching the recorded tool calls and final answers. Then compare the model before trying workflow RL. Both methods use only the training partition.</p><div class="button-row">${button("Teach this workflow", "new-plan", `data-kind="training" data-method="sft_env" data-dataset="${id}" ${disabled}`)}${button("Start workflow RL draft", "new-plan", `data-kind="training" data-method="grpo_env" data-dataset="${id}" ${disabled}`)}</div><p class="hint">Save your learning choices now. Connect compute and review a budget when ready. If RL produces no reward variation within a task, the run stops without exporting a model. Review the baseline or start with workflow SFT.</p></div><details><summary>Download training and eval files</summary>${Object.entries(
      e.files,
    )
      .map(
        ([file, hash]) =>
          `<div class="file-row"><div><strong>${esc(file)}</strong><small class="mono">${short(hash)}</small></div>${button("Download", "download", `data-file="${file}" ${disabled}`, "text-button")}</div>`,
      )
      .join(
        "",
      )}<p class="hint">The .eval files test answers given recorded context. Compare models above tests the sequence of tool actions as well.</p></details><details><summary>Data approval and source</summary>${kv(
      [
        ["Source", esc(e.spec.source_ref)],
        ["Approved by", esc(e.policy.approved_by)],
        ["Rights reference", esc(e.policy.rights_ref)],
        ["Principals", esc(e.policy.principals.join(", "))],
        ["Allowed uses", esc(e.policy.allowed_uses.join(", "))],
      ],
    )}${e.trace_source ? `<p>Built from ${e.trace_source.reviews.length} reviewed inbox examples. Capture and review hashes are preserved in the manifest.</p><p class="mono">Export: ${esc(e.trace_source.export_id)}</p><p class="hint">Files are retained separately. Source expiry or withdrawal blocks new downloads, benchmarks and managed training from this copy. Already-authorized work and external copies need separate review.</p>` : ""}<p class="hint">These are operator declarations. Redact sensitive fields before import. Per-user enterprise access control is not enabled.</p></details><p class="inline-note">${esc(e.boundary)}</p>${rawDetails(e, "Package manifest and hashes")}</details>`,
  );
  $("#detail-dialog").scrollTop = 0;
}

function importEnvironment() {
  openForm(
    "Import reviewed workflow traces",
    "Keep related work in the same group, such as an order, customer or repository. Groups stay together in train, dev or test.",
    [
      slugField("name", "Environment name"),
      {
        name: "format",
        label: "Export format",
        value: "tasks",
        options: [
          { value: "tasks", label: "Reviewed tasks" },
          { value: "chat_traces", label: "Sequential chat and tool traces" },
        ],
        required: true,
      },
      {
        name: "content",
        label: "JSONL records",
        type: "textarea",
        rows: 7,
        required: true,
        maxLength: 1048576,
        hint: "One approved task or trace per line. Up to 1 MiB here; CLI supports 8 MiB. Download the example to see the fields.",
      },
      {
        name: "evidence_kind",
        label: "Data origin",
        value: "customer",
        options: [
          { value: "customer", label: "Company data" },
          { value: "synthetic", label: "Synthetic examples" },
        ],
        required: true,
      },
      slugField("project", "Project"),
      {
        name: "source_ref",
        label: "Source reference",
        required: true,
        maxLength: 1000,
        hint: "Export, review or dataset reference. Do not include credentials.",
      },
      {
        name: "reviewer",
        label: "Data-use approver",
        required: true,
        maxLength: 160,
      },
      {
        name: "rights_ref",
        label: "Approval reference",
        required: true,
        maxLength: 1000,
      },
      {
        name: "principals",
        label: "Permitted people or services",
        required: true,
        maxLength: 1000,
        hint: "Comma-separated identities. No wildcards.",
      },
      confirmation(
        "This export is reviewed, redacted and approved for training and evaluation.",
      ),
    ],
    "Build environment",
    async (v) => {
      const e = await post("/v1/environments/imports", {
        name: v.name,
        format: v.format,
        content: v.content,
        evidence_kind: v.evidence_kind,
        source_ref: v.source_ref,
        policy: {
          tenant: state.workspace.tenant,
          project: v.project,
          principals: v.principals
            .split(",")
            .map((p) => p.trim())
            .filter(Boolean),
          allowed_uses: ["training", "evaluation"],
          approved_by: v.reviewer,
          rights_ref: v.rights_ref,
        },
      });
      await refresh();
      await inspectEnvironment(e.id);
      notify("Environment built. Training and evaluation groups are separate.");
    },
  );
}

function environmentLoadTest(spec = {}) {
  return spec.repetitions > 1 || spec.concurrency > 1 || spec.warmup_cases > 0 || spec.seed > 0;
}

function startModelComparison(model = "") {
  if (model && !state.endpoints.some(e => e.config.name === model))
    throw new Error("This model is no longer registered. Refresh Models and try again.");
  if (!state.endpoints.length) {
    showDetail("Compare with frontier models", "Evaluations",
      `<p>Add your model and an OpenAI, Anthropic or Gemini endpoint. Then choose a workflow and review the request budget.</p><div class="button-row">${button("Add a model", "inference-setup", "", "primary")}${button("View models", "page", 'data-id="inference"')}</div>`);
    return;
  }
  const items = state.environments.items.filter(e => e.source_eligibility?.usable !== false);
  if (!items.length) {
    showDetail("Choose evaluation tasks", "New comparison",
      `<p>Import a workflow or start with the synthetic example.</p><div class="button-row">${button("Use sample tasks", "env-example", "", "primary")}${button("Import workflow", "env-import")}</div>`);
    return;
  }
  const previous = model ? {models: [model]} : {};
  if (items.length === 1) return compareEnvironment(items[0].id, previous);
  showDetail("Choose evaluation tasks", "New comparison",
    `<div class="console-choices">${items.map(e => button(`<span><strong>${esc(e.name)}</strong><small>${esc(e.counts.dev)} development · ${esc(e.counts.test)} held-out · ${esc(e.evidence_kind)}</small></span>${icon("arrow")}`,
      "env-compare", `data-id="${esc(e.id)}" data-model="${esc(model)}"`, "console-choice")).join("")}</div>`);
}

function compareEnvironment(id, previous = {}) {
  if (!state.endpoints.length) {
    return startModelComparison();
  }
  const selected = state.endpoints.filter(e => (previous.models || []).includes(e.config.name));
  const protocol = previous.protocol || (selected.length && selected.every(e => e.config.tool_calling === "native") ? "native_tools" : "json_actions");
  openForm(
    "Benchmark models",
    "Same tasks. Pass rate, latency and cost per successful task. No requests until you review the budget.",
    [
      {
        name: "models",
        label: "Your model and baselines (up to four)",
        type: "choices",
        value: previous.models || [],
        options: state.endpoints.map((e) => ({
          value: e.config.name,
          label: `${e.config.name} · ${e.config.model}${["openai", "anthropic", "gemini", "river"].includes(e.config.provider) ? " · JSON actions" : ""}`,
        })),
      },
      {
        name: "protocol",
        label: "How the model uses tools",
        value: protocol,
        required: true,
        advanced: true,
        options: [
          {
            value: "native_tools",
            label: "Native tool calls · matches workflow RL",
          },
          {
            value: "json_actions",
            label: "JSON actions · text-only endpoints",
          },
        ],
        hint: "Use JSON actions for the OpenAI, Anthropic and Gemini presets. Every model gets the same protocol and recorded tool results. Native calls need registered tool support.",
      },
      {
        name: "split",
        label: "Evaluation partition",
        value: previous.split || "dev",
        required: true,
        options: [
          { value: "dev", label: "Development · use while iterating" },
          { value: "test", label: "Test · reserve for the final comparison" },
        ],
      },
      {
        name: "max_cases",
        label: "Tasks per model",
        type: "number",
        value: previous.max_cases || 3,
        min: 1,
        max: 20,
        required: true,
      },
      {
        name: "max_requests",
        label: "Maximum requests across models",
        type: "number",
        value: previous.max_requests || 24,
        min: 1,
        max: 256,
        required: true,
      },
      {name: "repetitions", label: "Repeats per task", type: "number", value: previous.repetitions || 1, min: 1, max: 10, required: true, advanced: true, hint: "Repeats measure variation; they do not add independent test examples."},
      {name: "concurrency", label: "Concurrent tasks", type: "number", value: previous.concurrency || 1, min: 1, max: 4, required: true, advanced: true},
      {name: "warmup_cases", label: "Warm-up tasks per model", type: "number", value: previous.warmup_cases || 0, min: 0, max: 5, required: true, advanced: true, hint: "Warm-up is excluded from quality and timing results. Its requests and charges still count."},
      {name: "seed", label: "Order seed", type: "number", value: previous.seed || 0, min: 0, max: 4294967295, required: true, advanced: true},
      {name: "deadline_seconds", label: "Request deadline (seconds)", type: "number", value: previous.deadline_seconds || 600, min: 1, max: 600, required: true, advanced: true, hint: "Stops new requests. Calls already sent may finish and incur charges."},
    ],
    "Preview comparison",
    async (v) => {
      if (!v.models.length || v.models.length > 4)
        throw new Error("Select one to four endpoints.");
      const providers = state.endpoints.filter(e => v.models.includes(e.config.name) &&
        e.credential_configured === false && inferenceKeyProvider(e)).map(e => e.config.provider);
      if (providers.length) v.personal_providers = [...new Set(providers)];
      const plan = await post(`/v1/environments/${id}/benchmark-plan`, v);
      showEnvironmentPreview(id, plan);
    },
    {advancedLabel: "Tools, repeats and load test", advancedOpen: environmentLoadTest(previous)},
  );
  const form = $("#action-form");
  form.addEventListener("change", event => {
    if (event.target.name !== "models") return;
    const names = [...form.querySelectorAll('input[name="models"]:checked')].map(input => input.value);
    if (state.endpoints.some(e => names.includes(e.config.name) && e.config.tool_calling !== "native"))
      form.elements.protocol.value = "json_actions";
  });
}

function comparisonCaptureSettings(plan) {
  if (!plan.capture_contracts) return '<p class="hint">Trace recording settings were not saved in this older report.</p>';
  return `<section class="comparison-capture-settings"><h3>Trace recording</h3>${Object.entries(plan.capture_contracts).map(([name, capture]) => `<div class="file-row"><div><strong>${esc(name)}</strong><small>${capture.mode === "off" ? "Capture off" : capture.mode === "metadata" ? "Timing and outcome only" : "Selected content: " + esc(traceFieldLabels(capture.fields))}${capture.mode === "off" ? "" : " · " + capture.retention_days + " day retention"}</small></div>${badge("Evaluation evidence")}</div>`).join("")}<p class="hint">Captured comparison requests stay out of training approval and managed exports. Capture is best-effort; reports can link only to records that reached the inbox. This does not change provider logging or its retention.</p></section>`;
}

const comparisonProviders = new Map([["openai", "OpenAI"], ["anthropic", "Anthropic"]]);

function comparisonKeyFields(plan) {
  const providers = plan.spec.personal_providers || [];
  if (!providers.length) return "";
  return `<section class="comparison-keys"><h3>Keys for this run</h3>
    <p class="hint">Your provider bills all calls to its models in this comparison. Keys stay in workspace memory until the run ends.</p>
    ${providers.map(provider => `<label>${comparisonProviders.get(provider)} API key
      <input id="comparison-${esc(provider)}-key" type="password" required maxlength="1024" autocomplete="off" spellcheck="false" autocapitalize="none" /></label>`).join("")}</section>`;
}

function comparisonHeaders(preview) {
  const headers = { "Idempotency-Key": preview.runId };
  const inputs = [];
  for (const provider of preview.plan.spec.personal_providers || []) {
    const label = comparisonProviders.get(provider);
    if (!label || globalThis.isSecureContext !== true)
      throw new Error("Use a secure workspace to submit personal keys.");
    const input = $(`#comparison-${provider}-key`);
    if (!input?.value || /[^!-~]|,/.test(input.value) || input.value.length > 1024) {
      input?.focus();
      throw new Error(`Enter your ${label} key without spaces.`);
    }
    headers[`X-Faraday-${label}-Key`] = input.value;
    inputs.push(input);
  }
  for (const input of inputs) { input.value = ""; input.disabled = true; }
  return headers;
}

function showEnvironmentPreview(id, plan) {
  const destinations = plan.spec.models.map((name) =>
    state.endpoints.find((e) => e.config.name === name),
  );
  const runId = crypto.randomUUID();
  state.environmentPreview = { id, plan, runId, started: false, needsReview: false };
  state.environmentWorker = plan.worker || null;
  showDetail(
    "Review comparison",
    "No model calls made",
    `<div id="environment-run-status" aria-live="polite"></div>${plan.blockers.length ? comparisonIssues(plan.issues) || `<p class="alert-box">${plan.blockers.map(esc).join("<br>")}</p>` : ""}${comparisonWorkerCard(plan.worker, true)}${kv([
      ["Tasks per model", plan.unique_tasks_per_model ?? plan.cases_per_model],
      ...(environmentLoadTest(plan.spec) ? [
        ["Measured trials per model", plan.measured_cases_per_model],
        ["Warm-up trials per model", plan.cases_per_model - plan.measured_cases_per_model],
        ["Concurrent tasks", plan.spec.concurrency],
        ["Order seed", plan.spec.seed],
      ] : []),
      ["Request deadline", `${plan.spec.deadline_seconds || 600} seconds`],
      ["Partition", esc(plan.spec.split)],
      ["Tool protocol", environmentProtocol(plan.spec.protocol)],
      ["Maximum model requests", plan.maximum_model_requests],
      ["Data origin", esc(plan.evidence_kind)],
    ])}${workflowRulesPreview(plan)}${environmentContracts(plan)}${comparisonCaptureSettings(plan)}<h3>Data goes to</h3>${destinations.map((e) => `<div class="file-row comparison-destination"><div><strong>${esc(e.config.name)} · ${esc(e.config.model)}</strong><small>${esc(e.config.base_url)}</small>${e.config.aws?.inference_profile ? `<small>Processing regions: ${e.config.aws.inference_profile.destination_regions.map(esc).join(", ")}</small>` : ""}<p class="hint">${esc(e.config.data_policy_ref)}</p></div></div>`).join("")}<h3>Budget allowance</h3>${Object.entries(
      plan.budgets,
    )
      .map(
        ([name, b]) =>
          `<p><strong>${esc(name)}</strong>: up to ${budgetMoney(b.reserved_usd)} held · ${budgetMoney(b.available_usd)} currently available</p>`,
      )
      .join(
        "",
      )}<p class="hint">Holds are conservative allowances, not quoted prices. Usage estimates do not release funds. Review provider charges in Inference.</p><p class="method-note">These are local configuration checks, not a network or model test. The selected endpoints receive task inputs, tool definitions and revealed recorded results. Reference answers stay on this instance. Confirm that each destination is permitted for this data.</p>${plan.blockers.length || plan.test_used ? "" : !plan.worker?.accepting ? `<p class="method-note">Refresh the preview when the worker has a free slot. Nothing has been submitted.</p>` : `${comparisonKeyFields(plan)}<label class="check-label"><input id="environment-approval" type="checkbox" />I approve these destinations, recording settings and request allowance.</label><div class="detail-actions">${button("Run comparison", "env-run", "", "primary")}</div>`}<div class="detail-actions comparison-preview-actions">${button("Refresh preview", "env-recheck", "", "secondary")}${button("Edit comparison", "env-edit", "", "secondary")}</div>`,
  );

  $("#detail-dialog").scrollTop = 0;
}

let environmentPoll = null;
let environmentRequestView = null;

function stopEnvironmentPolling() {
  if (environmentPoll) clearTimeout(environmentPoll.timer);
  environmentPoll = null;
  environmentRequestView = null;
}

function environmentRunActive(r) {
  return ["queued", "running", "stopping"].includes(r.execution?.state);
}

function environmentRunMessage(r) {
  const status = r.execution?.state || r.status;
  const messages = {
    queued: "Waiting for the current comparison. You can close this panel; the run stays queued.",
    running: "Results update as requests finish. You can leave this page and return to the report.",
    stopping: "Stop requested. An already-authorized request may finish. No next request will be authorized.",
    cancelled: "Stopped. Finished responses and budget holds are preserved below.",
    interrupted: "The operator restarted before this run finished. Nothing was retried. Review request holds before starting a new comparison.",
    blocked: "The approved run could not start. Check source permissions, endpoint availability and budget, then preview a new comparison.",
    failed: "The runner stopped unexpectedly. Inspect saved request IDs and budget holds before starting again.",
    incomplete: "This run has no background worker record. Inspect its original runner and request holds before retrying.",
    completed: "Comparison complete",
    stopped: "The comparison stopped before finishing. Review the request outcomes below.",
  };
  const reason = r.execution?.reason || r.stop_reason;
  if (reason === "source_permission_blocked")
    return "Source permission changed. No further requests were authorized. Earlier calls and their budget holds are preserved.";
  if (reason === "workflow_runtime_failed")
    return "The evaluation worker stopped before verifying the results. Request records and budget holds are saved. Review them before starting again; no model requests were retried.";
  if (reason === "run_deadline")
    return "The request deadline was reached. Authorized calls may finish; their responses and budget holds are preserved.";
  return messages[status] || "Inspect the saved report for this run.";
}

function comparisonRequestStatus(entry) {
  return ({blocked: "Blocked before reservation", not_recorded: "No reservation record",
    pending: "Pending · outcome unknown", failed: "Response failed", unknown: "Outcome unknown",
    completed: "Response received"})[entry.status] || "Inspect request";
}

function comparisonRequestExplanation(entry) {
  if (!entry.ledger_recorded)
    return entry.status === "blocked"
      ? "This attempt was rejected before a new request or money hold was reserved. Earlier requests keep their holds."
      : "An attempt ID exists, but no inference reservation is recorded. This does not prove whether an older runner finished. Inspect the original runner before trying again.";
  if (entry.status === "completed")
    return "The inference ledger recorded a response. A response alone does not establish task success or a final charge.";
  return "A request reservation exists. Its outcome or usage may be unknown. The hold remains until an operator records a charge using evidence; nothing was retried automatically.";
}

function comparisonRequestLog(r) {
  const entries = r.request_evidence || [], costs = r.request_costs;
  if (!costs) return "";
  return `<div class="comparison-costs">${kv([
    ["Recorded holds", budgetMoney(costs.held_usd)],
    ["Recorded charges", budgetMoney(costs.recorded_charges_usd)],
    ["Awaiting charge review", costs.awaiting_charge_review],
  ])}</div><p class="hint">Charges are recorded by your operator, not verified against a provider bill. Estimates never release holds. Ledger checked ${esc(timestamp(r.evidence_checked_at))}.</p>${costs.unrecorded_accounting ? `<p class="method-note">${costs.unrecorded_accounting} attempt(s) have incomplete ledger or budget evidence. The recorded totals above do not establish their cost.</p>` : ""}
  <h3 id="environment-request-log" tabindex="-1">Request log</h3>${entries.length ? `<div class="table-wrap"><table><thead><tr><th>Endpoint / step</th><th>Request state</th><th>Held</th><th></th></tr></thead><tbody>${entries.slice(-10).reverse().map(e => `<tr><td>${esc(e.endpoint || "Not recorded")}<small>${e.step ? `Step ${esc(e.step)} · ` : ""}${e.task_id ? esc(short(e.task_id)) : "Task not recorded"}</small></td><td>${esc(comparisonRequestStatus(e))}</td><td>${e.budget ? budgetMoney(e.budget.held_usd) : e.status === "blocked" ? "None reserved" : "Unknown"}</td><td>${button("Inspect request", "env-request", `data-id="${esc(e.id)}" data-run-id="${esc(r.id)}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div><p class="hint">Latest ${Math.min(10, entries.length)} of ${entries.length} recorded attempts. Download the report for the full log. An attempt ID alone does not prove a model call or charge.</p>` : '<p class="hint">No request attempts recorded.</p>'}`;
}

async function showComparisonRequest(runId, requestId) {
  stopEnvironmentPolling();
  const view = {epoch: state.epoch};
  environmentRequestView = view;
  const report = await api(`/v1/environments/reports/${runId}`);
  if (environmentRequestView !== view || state.epoch !== view.epoch || !connected()) return;
  const entry = (report.request_evidence || []).find(e => e.id === requestId);
  if (!entry) throw new Error("This attempt is not in the saved comparison report.");
  showDetail(
    "Request evidence", "Comparison request",
    `<div class="button-row">${button("Back to comparison", "env-report", `data-id="${esc(runId)}"`)}${entry.review_budget ? button("Review budget", "inference-budget-detail", `data-name="${esc(entry.review_budget)}" data-run-id="${esc(runId)}"`) : ""}</div><h3>${esc(comparisonRequestStatus(entry))}</h3><p class="method-note">${esc(comparisonRequestExplanation(entry))}</p>${entry.failure ? comparisonIssues([entry.failure], "Recorded stop reason") : ""}${kv([
      ["Endpoint", esc(entry.endpoint || "Not recorded")],
      ["Task", `<span class="mono">${esc(entry.task_id || "Not recorded")}</span>`],
      ["Step", esc(entry.step || "Not recorded")],
      ["Attempted", entry.attempted_at ? esc(timestamp(entry.attempted_at)) : "Not recorded"],
      ["Attempt ID", `<span class="mono">${esc(entry.id)}</span>`],
      ["Ledger checked", esc(timestamp(report.evidence_checked_at))],
    ])}<section class="method-note"><h3>Captured trace</h3>${entry.captured_trace ? `<p>${esc(labelStatus(entry.captured_trace.status))} · Evaluation evidence. Kept out of training.</p>${button("Open captured trace", "trace-open", `data-id="${esc(entry.captured_trace.id)}"`, "text-button")}` : '<p>No capture is linked to this request. Capture may be off, pending or omitted. Refresh the report after checking delivery.</p>'}</section>${entry.ledger_recorded ? inferenceChargeDetails(entry, runId) : '<p class="hint">There is no recorded reservation to reconcile for this attempt.</p>'}${rawDetails(entry, "Request metadata")}`,
  );
  $("#detail-dialog").scrollTop = 0;
}

function comparisonMeasurements(r) {
  const metrics = r.comparison_metrics;
  if (!metrics?.rows) return `<div class="table-wrap"><table><thead><tr><th>Endpoint</th><th>Passed</th><th>Coverage gaps</th><th>Finished / planned</th></tr></thead><tbody>${r.summary.map(s => `<tr><td>${esc(s.model)}</td><td>${s.passed}</td><td>${s.coverage_gaps}</td><td>${s.completed_cases} / ${s.planned_cases}</td></tr>`).join("")}</tbody></table></div>`;
  const load = environmentLoadTest(r.plan?.spec);
  const cost = value => value === null || value === undefined ? "Unknown" : Number(value) > 0 && Number(value) < 0.000001 ? "< $0.000001" : "$" + esc(Number(value).toLocaleString(undefined, {maximumFractionDigits: 6}));
  const timing = (row, percentile) => row.rollout_ms.complete ? `${Number(row.rollout_ms[percentile]).toLocaleString(undefined, {maximumFractionDigits: 1})} ms` : row.complete ? "Not measured" : "Incomplete";
  const price = row => !row.complete ? "Incomplete run" : !metrics.attribution_known ? "Check request records" : !row.model_cost.complete ? "Review charges" : !row.passed ? "No passing tasks" : cost(row.model_cost.usd_per_passed_task);
  const estimate = row => !row.complete ? "Incomplete run" : !row.token_estimate?.complete ? "Unknown" : !row.passed ? "No passing tasks" : cost(row.token_estimate.usd_per_passed_task);
  const throughput = row => row.throughput?.complete ? Number(row.throughput.trials_per_second).toLocaleString(undefined, {maximumFractionDigits: 3}) : row.complete ? "Not measured" : "Incomplete";
  return `<section class="comparison-measurements"><div class="section-title"><h3>Compare results</h3>${metrics.rows.length > 1 && r.id ? button("Compare with baseline", "env-paired-open", `data-id="${esc(r.id)}"`, "text-button") : ""}</div>
    ${load ? `<p class="hint">${esc(r.plan.unique_tasks_per_model)} independent tasks · ${esc(r.plan.spec.repetitions)} repeats · ${esc(r.plan.spec.concurrency)} concurrent · ${esc(r.plan.cases_per_model - r.plan.measured_cases_per_model)} warm-up / model</p>` : ""}
    <div class="table-wrap"><table><thead><tr><th>Model</th><th>${load ? "Trials" : "Tasks"} passed</th><th>Rollout p50</th><th>Rollout p95</th>${load ? "<th>Trials / s</th>" : ""}<th>Token estimate / pass</th><th>Model cost / pass</th></tr></thead><tbody>${metrics.rows.map(row => `<tr><td><strong>${esc(row.model)}</strong><small>${row.request_failures ? `${esc(row.request_failures)} request(s) blocked or failed` : row.complete ? "Complete" : `${esc(row.completed_cases)} / ${esc(row.planned_cases)} finished`}</small></td><td>${row.request_failures && row.completed_cases === row.request_failures ? "Not measured" : `${esc(row.passed)} / ${esc(row.planned_cases)}${row.pass_rate === null ? "" : `<small>${(row.pass_rate * 100).toFixed(1)}%</small>`}`}${row.coverage_gaps ? `<small>${esc(row.coverage_gaps)} outside recorded path</small>` : ""}</td><td>${timing(row, "p50")}</td><td>${timing(row, "p95")}</td>${load ? `<td>${throughput(row)}</td>` : ""}<td><strong>${estimate(row)}</strong><small>Estimate, not a charge</small></td><td><strong>${price(row)}</strong><small>Recorded ${cost(row.model_cost.recorded_charges_usd)} · held ${cost(row.model_cost.held_usd)}</small></td></tr>`).join("")}</tbody></table></div>
    <details class="comparison-method"><summary>What these numbers include</summary><p>Rollout time covers model calls and recorded tool results. It excludes queueing, Harbor verification and live-system work. Percentiles appear only when every planned measured task has a finished timing.</p>
    ${load ? "<p>Each endpoint runs in separate batches at the selected concurrency. Throughput includes batch setup and verification time. Warm-up is excluded from quality, latency and throughput; caches are not cleared or independently verified. Repeated trials do not increase the number of independent test examples.</p>" : ""}
    <p>Token estimates use provider-reported usage and the reviewed rates, including reasoning once. They include failed attempts and warm-up, stay unknown when any usage or needed cache detail is missing, and do not release budget holds. They exclude other operating costs.</p><p>Model cost per pass includes recorded charges for failed tasks too. Warm-up charges also count. It stays unavailable until the run is complete and all request holds and outcomes are resolved. Charges are operator-reviewed, not provider-verified. Training, review, hosting, storage and other operating costs are excluded.</p><p>These are observations from this run, not proof that a model is faster, cheaper or ready for production.</p></details></section>`;
}

function workflowRulesPreview(plan) {
  if (plan.spec.split !== "test") return "";
  if (plan.test_used) return `<section class="detail-section"><h3>Final test already used</h3><p class="hint">Open the saved report. Use development tasks for another comparison.</p>${button("Saved rules", "env-rules-open", `data-id="${esc(plan.environment_id)}"`)}</section>`;
  const rule = plan.evaluation_policy;
  return `<section class="detail-section"><h3>Final-test criteria</h3>${rule ?
    `<p>${esc(rule.name)} · Frozen before this test</p><p class="hint">Minimum pass rate ${esc(Number(rule.criteria.min_pass_rate) * 100)}% · ${esc(rule.criteria.min_independent_groups)} independent groups</p>${button("Download criteria", "env-rules-download", `data-id="${esc(rule.id)}"`, "text-button")}` :
    `<p class="hint">Set the quality, latency and cost thresholds before running the final test.</p>${button("Set criteria", "env-rules-freeze")}${button("Saved rules", "env-rules-open", `data-id="${esc(plan.environment_id)}"`, "text-button")}`}</section>`;
}

function workflowEvaluationResults(report) {
  const result = report.evaluation;
  if (!result) return "";
  if (result.state !== "assessed") return '<section class="detail-section"><h3>Final-test criteria</h3><p class="alert-box">The saved criteria could not be verified. Assessment is unavailable.</p></section>';
  const labels = {pass_rate:"Pass rate",independent_groups:"Independent groups",group_confidence_lower:"Group pass-rate lower bound (95%)",
    critical_tasks:"Failed critical trials",recorded_rollout_p95_ms:"Recorded rollout p95",full_cost_per_pass_usd:"Estimated cost per passing task"};
  const value = (key,n) => n === null || n === undefined ? "Unknown" : key === "pass_rate" || key === "group_confidence_lower" || key.startsWith("tool:") ?
    esc((Number(n) * 100).toFixed(1)) + "%" : key.endsWith("_usd") ? "$" + esc(Number(n).toLocaleString(undefined,{maximumFractionDigits:8})) : esc(n) + (key.endsWith("_ms") ? " ms" : "");
  const states = {passed:"Criteria met",failed:"Criteria not met",incomplete:"Incomplete"};
  return `<section class="detail-section"><div class="section-title"><h3>Final-test criteria</h3>${button("Download criteria", "env-rules-download", `data-id="${esc(result.policy.id)}"`, "text-button")}</div>
    <p class="hint">${esc(result.name)} · Recorded tasks · ${esc(result.evidence_kind)}${result.exploratory ? " · Exploratory" : ""}</p>
    ${result.rows.map(row => `<details class="workflow-evaluation-row"><summary>${esc(row.endpoint)} · ${states[row.state] || "Incomplete"}</summary><div class="table-wrap"><table><thead><tr><th>Criterion</th><th>Measured</th><th>Threshold</th><th>Result</th></tr></thead><tbody>${row.checks.map(c => `<tr><td>${esc(labels[c.key] || c.key.replace(/^tool:/,"Tool: "))}</td><td>${value(c.key,c.actual)}</td><td>${value(c.key,c.limit)}</td><td>${esc(labelStatus(c.state))}</td></tr>`).join("")}</tbody></table></div></details>`).join("")}
    <details><summary>Scope and independence review</summary><p>${esc(result.independence_ref)}</p><p>Independence is declared by the reviewer. Faraday records test use on this instance. Imported copies and external access are not tracked. Group confidence uses a 95% Wilson lower bound; every measured trial in a group must pass. Cost estimates use the frozen assumptions at expected monthly volume and current reviewed charges. Recorded rollout timing excludes live tool work.</p><p>These criteria do not deploy or select a model. Production is unchanged.</p></details></section>`;
}

function environmentReportContent(r) {
  const status = r.execution?.state || r.status;
  const finished = r.summary.reduce((n, s) => n + s.completed_cases, 0);
  const planned = r.plan.cases_per_model * r.plan.spec.models.length;
  const current = r.cases.find((c) => ["pending", "running"].includes(c.status));
  return `<div class="comparison-progress" data-run-state="${esc(status)}"><div class="button-row">${badge(status)}${badge(r.plan.evidence_kind)}</div><h3>${esc(environmentRunMessage(r))}</h3><div class="comparison-counts"><div><strong>${finished} <span>/ ${planned}</span></strong><small>${environmentLoadTest(r.plan.spec) ? "Trials finished" : "Tasks finished"}</small></div><div><strong>${r.responses_received} <span>/ up to ${r.plan.maximum_model_requests}</span></strong><small>Responses received</small></div><div><strong>${r.request_accounting.pending}</strong><small>Requests pending</small></div></div><progress aria-label="Tasks finished" max="${Math.max(planned, 1)}" value="${finished}"></progress>${current && environmentRunActive(r) ? `<p class="hint">Current task: <strong>${esc(current.model)}</strong> · <span class="mono">${short(current.task_id)}</span></p>` : ""}<p class="hint">${r.execution?.started_at ? `Started ${esc(timestamp(r.execution.started_at))}. ` : ""}${r.execution?.finished_at ? `Finished ${esc(timestamp(r.execution.finished_at))}.` : ""}</p></div>
    ${comparisonIssues([...(r.execution?.issues || []), ...(r.request_issues || [])], "Recorded stop reason")}${comparisonMeasurements(r)}${workflowEvaluationResults(r)}<p class="hint">Coverage gaps mean an action was outside the recorded path. They do not show whether it would succeed in the live system.</p>
    <h3>Requests and cost</h3>${kv([
      ["Reserved requests", r.request_accounting.reserved_attempts],
      ["Unknown outcomes", r.request_accounting.unknown],
      ["Failed requests", r.request_accounting.failed],
      ["No reservation record", r.request_accounting.not_reserved],
    ])}<p class="hint">Stopping does not release budget holds. Usage estimates are not final provider charges. Review holds in Inference.</p>
    ${comparisonRequestLog(r)}
    ${r.cases.length ? `<div class="table-wrap"><table><thead><tr><th>Endpoint / task</th><th>Outcome</th><th>Tokens</th><th>Token estimate</th></tr></thead><tbody>${r.cases.map((c) => `<tr><td>${esc(c.model)}<small>${short(c.task_id)}${environmentLoadTest(r.plan.spec) ? ` · ${c.phase === "warmup" ? "Warm-up" : "Round " + esc(c.repetition)}` : ""}</small></td><td>${esc(labelStatus(c.status))}</td><td>${c.usage_complete && !["pending", "running"].includes(c.status) ? c.tokens : "Unknown"}</td><td>${c.estimated_token_cost_usd === null || ["pending", "running"].includes(c.status) ? "Unknown" : "$" + esc(c.estimated_token_cost_usd)}</td></tr>`).join("")}</tbody></table></div>` : `<p class="method-note">${environmentRunActive(r) ? "No model response yet. Results appear here as the run progresses." : "No model responses were recorded for this run."}</p>`}
    ${!environmentRunActive(r) ? rawDetails(r, "Results, approval and request IDs") : ""}`;
}

function environmentViewCurrent(view) {
  return environmentPoll === view && view.epoch === state.epoch &&
    connected() && $("#detail-dialog").open &&
    $("#environment-results")?.dataset.id === view.id;
}

function updateEnvironmentReport(view, r) {
  if (!environmentViewCurrent(view)) return;
  const wasActive = environmentRunActive(view.report || {});
  view.report = r;
  $("#environment-results").innerHTML = environmentReportContent(r);
  const review = $("#environment-review-again");
  if (review) review.hidden = environmentRunActive(r) || r.status === "incomplete";
  const stop = $("#environment-stop");
  stop.hidden = !environmentRunActive(r);
  stop.disabled = r.execution?.state === "stopping" || view.stopping;
  stop.textContent = r.execution?.state === "stopping" ? "Stop requested" : r.plan?.spec?.concurrency > 1 ? "Stop after current requests" : "Stop after current request";
  $("#environment-live-status").textContent = `${labelStatus(r.execution?.state || r.status)} · ${r.responses_received} ${r.responses_received === 1 ? "response" : "responses"} received${environmentRunActive(r) ? " · Updating automatically" : ""}`;
  $("#environment-live-status").className = "hint";
  const previous = state.environmentReports.findIndex((item) => item.id === r.id);
  if (previous < 0) state.environmentReports.unshift(r);
  else state.environmentReports[previous] = r;
  if (!environmentRunActive(r)) {
    render();
    if (wasActive) refreshEnvironmentWorker();
  }
}

async function pollEnvironmentReport(view) {
  if (!environmentViewCurrent(view) || view.polling) return;
  view.timer = null;
  view.polling = true;
  const version = view.version;
  try {
    const report = await api(`/v1/environments/reports/${view.id}`);
    if (!environmentViewCurrent(view)) return;
    view.readFailures = 0;
    // A stop response takes precedence over an older in-flight GET.
    if (version === view.version) updateEnvironmentReport(view, report);
    if (environmentRunActive(view.report))
      view.timer = setTimeout(() => pollEnvironmentReport(view), 1000);
  } catch (error) {
    if (environmentViewCurrent(view)) {
      $("#environment-live-status").className = "hint connection-warning";
      const delay = [2000, 5000, 15000, 30000][view.readFailures || 0];
      view.readFailures = (view.readFailures || 0) + 1;
      if (error.retryableRead && delay !== undefined) {
        $("#environment-live-status").textContent = `Connection interrupted. Showing the last saved result. Checking again in ${delay / 1000} seconds. No run was retried.`;
        view.timer = setTimeout(() => pollEnvironmentReport(view), delay);
      } else {
        $("#environment-live-status").textContent = "Updates paused. Use Refresh report to check the saved result. No run was retried.";
      }
    }
  } finally {
    view.polling = false;
  }
}

async function showEnvironmentReport(id) {
  stopEnvironmentPolling();
  const view = {id, epoch: state.epoch, version: 0, stopping: false};
  environmentPoll = view;
  const r = await api(`/v1/environments/reports/${id}`);
  if (environmentPoll !== view || view.epoch !== state.epoch) return;
  showDetail(
    "Workflow comparison",
    "Recorded-path benchmark",
    `<div class="button-row">${button("Back to workflow", "env-open", `data-id="${esc(r.plan.environment_id)}"`, "text-button")}</div><div id="environment-live-status" class="hint" role="status" aria-live="polite"></div><div class="button-row comparison-controls">${button("Stop after current request", "env-stop", `id="environment-stop" data-id="${esc(id)}"`)}${button("Refresh report", "env-report", `data-id="${esc(id)}"`)}${button("Download report", "env-export-report", `data-id="${esc(id)}"`)}${button("Review requests", "env-request-log")}${button("Cost plan", "env-cost-plan", `data-id="${esc(id)}"`)}${button("Review a new comparison", "env-review-again", `id="environment-review-again" data-id="${esc(id)}"`)}</div><div id="environment-results" data-id="${esc(id)}"></div>${kv([
      ["Run ID", `<span class="mono">${esc(r.id)}</span>`],
      ["Partition", esc(r.plan.spec.split)],
      ["Tool protocol", environmentProtocol(r.plan.spec.protocol)],
    ])}${environmentContracts(r.plan)}<p class="inline-note">${esc(r.meaning)}</p>`,
  );
  environmentPoll = view;
  state.selected = {type: "environment-report", id, record: r};
  updateEnvironmentReport(view, r);
  $("#detail-dialog").scrollTop = 0;
  if (environmentRunActive(r))
    view.timer = setTimeout(() => pollEnvironmentReport(view), 1000);
}

async function environmentAction(action, b) {
  if (action.startsWith("env-paired-")) return workflowComparisonAction(action, b);
  if (action.startsWith("env-rules-")) return workflowEvaluationAction(action, b);
  if (action.startsWith("env-cost-")) return workflowCostAction(action, b);
  if (action === "env-request-log") {
    $("#environment-request-log")?.scrollIntoView({block: "start"});
    $("#environment-request-log")?.focus({preventScroll: true});
  }
  if (action === "env-request") await showComparisonRequest(b.dataset.runId, b.dataset.id);
  if (action === "env-worker-refresh") await refreshEnvironmentWorker();
  if (action === "env-recheck") {
    const preview = state.environmentPreview;
    if (!preview || preview.started) return;
    const epoch = state.epoch;
    const plan = await post(`/v1/environments/${preview.id}/benchmark-plan`, preview.plan.spec);
    if (state.epoch === epoch && state.environmentPreview === preview && $("#environment-run-status") && $("#detail-dialog").open)
      showEnvironmentPreview(preview.id, plan);
  }
  if (action === "env-review-again") {
    const view = environmentPoll;
    if (!view || !environmentViewCurrent(view) || environmentRunActive(view.report) || view.report.status === "incomplete") return;
    compareEnvironment(view.report.plan.environment_id, view.report.plan.spec);
  }
  if (action === "env-example") {
    const e = await post("/v1/environments/example");
    await refresh();
    await inspectEnvironment(e.id);
    notify("Synthetic environment ready. No model or live system was called.");
  }
  if (action === "env-import") importEnvironment();
  if (action === "env-open") {
    if (state.page !== "environments") navigate("environments");
    await inspectEnvironment(b.dataset.id);
  }
  if (action === "env-template") {
    const e = await api("/v1/environments/example-file");
    saveBlob(
      new Blob([e.content], { type: "application/x-ndjson" }),
      "workflow-example.jsonl",
    );
  }
  if (action === "env-cli")
    showDetail(
      "Workflow environments",
      "CLI",
      `<pre class="code">${esc("faraday env example\nfaraday env build environment.yaml traces.jsonl\nfaraday env benchmark ENV_ID --model baseline --model candidate\n# After reviewing destinations and allowance:\nfaraday env benchmark ENV_ID --model baseline --model candidate --run\nfaraday env report RUN_ID\n# Stop a Studio/background run on the same host:\nfaraday env stop RUN_ID")}</pre><p class="hint">CLI previews use saved endpoint and budget configuration on the same operator host. CLI benchmark --run is synchronous. Studio runs in the background; use its report or env stop to request a stop.</p>`,
    );
  if (action === "env-verify") {
    const r = await post(`/v1/environments/${b.dataset.id}/verify`);
    $("#environment-output").innerHTML =
      `<p class="method-note">${r.checked} reference paths passed. No model called. This checks the recorded tasks and grader, not model quality.</p>`;
  }
  if (action === "env-compare") compareEnvironment(b.dataset.id, b.dataset.model ? {models: [b.dataset.model]} : {});
  if (action === "env-model-benchmark") startModelComparison(b.dataset.model || "");
  if (action === "env-edit") {
    const preview = state.environmentPreview;
    if (preview && !preview.started)
      compareEnvironment(preview.id, preview.plan.spec);
  }
  if (action === "env-report") await showEnvironmentReport(b.dataset.id);
  if (action === "env-stop") {
    const view = environmentPoll;
    if (!view || !environmentViewCurrent(view) || view.stopping || view.report.execution?.state === "stopping" || !environmentRunActive(view.report)) return;
    view.stopping = true;
    view.version++;
    try {
      const r = await post(`/v1/environments/reports/${view.id}/stop`);
      view.stopping = false;
      updateEnvironmentReport(view, r);
      if (environmentViewCurrent(view) && environmentRunActive(r) && !view.polling && !view.timer)
        view.timer = setTimeout(() => pollEnvironmentReport(view), 1000);
    } catch (error) {
      if (environmentViewCurrent(view)) {
        view.stopping = false;
        $("#environment-live-status").textContent = "Stop outcome unknown. Refresh this report to check whether it was saved.";
      }
      throw error;
    }
  }
  if (action === "env-export-report")
    saveBlob(
      new Blob([json(await api(`/v1/environments/reports/${b.dataset.id}`))], {
        type: "application/json",
      }),
      `workflow-report-${b.dataset.id}.json`,
    );
  if (action === "env-run") {
    const preview = state.environmentPreview;
    if (!preview || preview.started || preview.needsReview)
      throw new Error(
        "Refresh the preview or inspect the saved report before starting another run.",
      );
    if (!$("#environment-approval").checked)
      throw new Error(
        "Review and approve destinations and the request allowance first.",
      );
    const headers = comparisonHeaders(preview);
    preview.started = true;
    $('[data-action="env-edit"]').disabled = true;
    $('[data-action="env-recheck"]').disabled = true;
    $("#detail-label").textContent = "Submitting comparison";
    $("#environment-approval").disabled = true;
    $("#environment-run-status").innerHTML =
      `<p>Saving the approved run. You can close this panel and find it in Recent comparisons.</p><p class="mono">${preview.runId}</p>`;
    let accepted = false;
    try {
      await api(`/v1/environments/${preview.id}/runs`, {
        method: "POST",
        headers,
        body: json({ ...preview.plan.spec, approved: true, approved_plan: preview.plan.approval_digest }),
      });
      accepted = true;
      await refresh();
      if (state.environmentPreview === preview && $("#environment-run-status") && $("#detail-dialog").open)
        await showEnvironmentReport(preview.runId);
    } catch (error) {
      if (
        state.environmentPreview === preview &&
        $("#environment-run-status")
      ) {
        $("#detail-dialog").scrollTop = 0;
        const admission = error.comparisonAdmission;
        const rejected = !accepted && error.status === 409 && admission?.run_id === preview.runId && admission.state === "rejected";
        if (rejected) {
          preview.started = false;
          preview.needsReview = true;
          $("#environment-approval").checked = false;
          $('[data-action="env-edit"]').disabled = false;
          $('[data-action="env-recheck"]').disabled = false;
          $("#environment-run-status").innerHTML = `<p class="method-note">This attempt did not submit a run. Refresh the preview after resolving the checks below.</p>${comparisonIssues(admission.issues)}`;
          $("#detail-label").textContent = "Not submitted";
        } else {
          const known = accepted || (error.status === 409 && admission?.run_id === preview.runId && admission.state === "existing");
          $("#environment-run-status").innerHTML = `<p class="alert-box">${known ? "This run was saved. Open its report; do not submit it again." : "Submission outcome is unknown. Check the saved report before starting another run."}</p><p class="hint">${esc(error.message)}</p>${button("Check saved report", "env-report", `data-id="${preview.runId}"`)}`;
        }
      }
      throw error;
    }
  }
}
