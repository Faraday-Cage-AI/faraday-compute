"use strict";
const $ = (selector) => document.querySelector(selector);
const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const json = (value) => JSON.stringify(value, null, 2);
const short = (value) => String(value || "").slice(0, 10);
const names = {
  overview: "Overview",
  data: "Data",
  environments: "Environments",
  traces: "Trace inbox",
  training: "Training runs",
  evals: "Evaluations",
  models: "Models",
  inference: "Inference",
  reviews: "Reviews",
  deployment: "Deployment",
  developer: "Developer tools",
};
const icons = {
  overview:
    '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  data: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v7c0 4 16 4 16 0V5M4 12v7c0 4 16 4 16 0v-7"/>',
  training: '<path d="m12 3-8 5 8 5 8-5-8-5ZM4 12l8 5 8-5M4 16l8 5 8-5"/>',
  evals: '<path d="M5 3h14v18H5zM8 8l1 1 2-2M13 8h3M8 14l1 1 2-2M13 14h3"/>',
  models: '<path d="m12 3 9 5v9l-9 5-9-5V8l9-5Zm0 9 9-4M12 12 3 8M12 12v10"/>',
  inference: '<path d="M4 4h16v12H9l-5 4V4Z"/><path d="m9 8 3 2-3 2m5 0h2"/>',
  reviews:
    '<rect x="4" y="3" width="16" height="18" rx="3"/><path d="m8 12 3 3 5-6"/>',
  deployment:
    '<rect x="3" y="3" width="18" height="7" rx="2"/><rect x="3" y="14" width="18" height="7" rx="2"/><path d="M7 6h.01M7 17h.01M12 6h5M12 17h5"/>',
  code: '<path d="m8 6-6 6 6 6m8-12 6 6-6 6M14 3l-4 18"/>',
  external:
    '<path d="M14 3h7v7m0-7-11 11M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/>',
  search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  refresh: '<path d="M20 7a8 8 0 1 0 0 10M20 3v5h-5"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  arrow: '<path d="M5 12h14m-5-5 5 5-5 5"/>',
  menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
};
const icon = (name) =>
  `<svg viewBox="0 0 24 24" aria-hidden="true">${icons[name] || icons.models}</svg>`;
document
  .querySelectorAll("[data-icon]")
  .forEach((el) => (el.innerHTML = icon(el.dataset.icon)));
const state = {
  token: "",
  session: null,
  checkingSession: true,
  reopeningSession: false,
  sessionIssue: "",
  connectionIssue: "",
  epoch: 0,
  page: "overview",
  workspace: null,
  plans: [],
  trainingDrafts: { items: [], errors: [], truncated: false },
  managed: newManagedState(),
  trainingRecords: newTrainingRecords(),
  modelInventory: newModelInventory(),
  corrections: [],
  capabilities: [],
  reports: [],
  loadTests: [],
  policies: [],
  scorecards: [],
  profiles: [],
  endpoints: [],
  inferenceRequests: [],
  inferenceAliases: {items: [], errors: [], next_cursor: null},
  environments: { items: [], errors: [] },
  environmentReports: [],
  environmentWorker: null,
  environmentPreview: null,
  traces: { items: [], next_cursor: null },
  traceDelivery: null,
  traceRetention: null,
  traceLive: newTraceLiveState(),
  traceEnvironmentPreview: null,
  traceCredentials: { items: [], errors: [] },
  inference: newInferenceState(),
  providerConfiguration: null,
  providerDraft: null,
  schemas: {},
  apiPaths: {},
  apiExample: null,
  selected: null,
  consoleLists: newConsoleLists(),
  dataTab: "snapshots",
  reviewTab: "corrections",
  filter: "",
  updated: null,
};
let noticeTimer, submitAction, sessionTimer;
const connected = () => Boolean(state.token || state.session);
function notify(message, error = false) {
  clearTimeout(noticeTimer);
  const n = $("#notice");
  n.textContent = message;
  n.className = "notice" + (error ? " error" : "");
  n.hidden = false;
  noticeTimer = setTimeout(() => (n.hidden = true), error ? 12000 : 6500);
}
async function api(path, options = {}) {
  const write = options.method && !["GET", "HEAD"].includes(options.method.toUpperCase());
  if (write) activeStudioWrites++;
  try {
    return await apiRequest(path, options);
  } finally {
    if (write) activeStudioWrites--;
  }
}
async function apiRequest(path, options = {}) {
  if (!connected()) throw new Error("Connect to this instance first.");
  const epoch = state.epoch;
  let response;
  const { timeoutMs = 30000, raw = false, signal, ...fetchOptions } = options;
  try {
    response = await fetch(path, {
      ...fetchOptions,
      headers: {
        ...(state.token ? { Authorization: `Bearer ${state.token}` } : {}),
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
        ...(state.session ? { "X-Faraday-CSRF": "1" } : {}),
        ...options.headers,
      },
      cache: "no-store",
      credentials: "same-origin",
      redirect: "error",
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(timeoutMs)]) : AbortSignal.timeout(timeoutMs),
    });
  } catch {
    throw transportError(!options.method || options.method === "GET");
  }
  if (epoch !== state.epoch)
    throw new Error("The connection changed. Reconnect to load this record.");
  if (!response.ok) {
    if (state.session && (response.status === 401 ||
        (response.status === 403 && response.headers.get("X-Faraday-Authentication") === "company"))) {
      const denied = response.status === 403;
      expireSession(denied
        ? "Company access was not accepted. Check access, then sign in again."
        : undefined, !denied);
      throw new Error(
        denied ? "Company access was not accepted. No request was retried."
          : "Your company session ended. Sign in again. No request was retried.",
      );
    }
    let body = {};
    try {
      body = await response.json();
    } catch {}
    const detail = body.detail;
    const error = new Error(
      response.status === 401
        ? "Token not accepted. Check the token for this instance."
        : typeof detail === "string"
          ? detail
          : Array.isArray(detail)
            ? detail
                .map((d) => `${validationLabel(d.loc)}: ${d.msg}`)
                .join("\n")
            : `Request failed (${response.status}).`,
    );
    error.fields = Array.isArray(detail) ? detail : [];
    error.requestId = body.request_id;
    error.notAdmitted = response.headers?.get?.("X-Faraday-Request-Accepted") === "false";
    error.comparisonAdmission = body.comparison_admission;
    error.status = response.status;
    error.retryableRead = (!options.method || options.method === "GET") &&
      response.status >= 500 && response.status <= 599;
    throw error;
  }
  if (raw) return response;
  let result;
  try {
    result = await (options.blob ? response.blob() : response.json());
  } catch {
    // A proxy response or a truncated body is not evidence that a write failed.
    // Do not expose a parser error that may contain response content.
    throw transportError(!options.method || options.method === "GET");
  }
  if (epoch !== state.epoch)
    throw new Error("The connection changed. Reconnect to load this record.");
  return result;
}
function validationField(location = []) {
  const form = $("#action-form");
  const parts = location.filter((x) => x !== "body");
  if (form.dataset.managedRun === "true" && parts[0] === "source")
    return form.elements.namedItem("source");
  if (form.dataset.traceCredential === "true" && parts[0] === "capture")
    return form.elements.namedItem(parts.at(-1));
  const name =
    form.dataset.providerSetup === "true" && parts[0] === "targets"
      ? `${parts[2]}_${parts[1]}`
      : parts.join(".");
  return form.elements.namedItem(name);
}
function validationLabel(location = []) {
  const input = validationField(location);
  if (input?.closest) {
    const label = input.closest("label");
    const title = [...(label?.childNodes || [])]
      .filter((n) => n.nodeType === Node.TEXT_NODE)
      .map((n) => n.textContent)
      .join("")
      .trim();
    const group = input
      .closest("fieldset")
      ?.querySelector("legend")?.textContent;
    if (title) return [group, title].filter(Boolean).join(" · ");
  }
  return location.length
    ? location
        .map((x) => (typeof x === "number" ? x + 1 : labelStatus(x)))
        .join(" → ")
    : "Configuration";
}
function focusInvalidField(error) {
  for (const item of error.fields || []) {
    const input = validationField(item.loc);
    if (input && !input.disabled && input.focus) {
      let parent = input.parentElement;
      while (parent) {
        if (parent.tagName === "DETAILS") parent.open = true;
        parent = parent.parentElement;
      }
      input.focus();
      break;
    }
  }
}
const post = (path, body) =>
  api(path, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
function requireConnection() {
  if (state.checkingSession) {
    notify("Opening your workspace. Only saved state is being checked.");
    return false;
  }
  if (state.connectionIssue && !state.workspace) {
    connectCompanySession();
    return false;
  }
  if (connected()) return true;
  if (state.sessionIssue) {
    location.reload();
    return false;
  }
  $("#connect-dialog").showModal();
  return false;
}
function art(kind) {
  return (state.workspace?.artifacts || []).filter((a) => a.kind === kind);
}
function labelStatus(status) {
  return String(status || "Unknown").replaceAll("_", " ");
}
function badge(value, kind) {
  const s = String(value || "unknown");
  kind =
    kind ||
    (["approved", "ready", "active", "passed", "Connected"].includes(s)
      ? "good"
      : ["failed", "rejected", "delete_failed", "blocked"].includes(s)
        ? "bad"
        : ["pending", "applying", "submitted", "deleting"].includes(s)
          ? "warn"
          : s === "synthetic"
            ? "purple"
            : "");
  return `<span class="badge ${kind}">${esc(labelStatus(s))}</span>`;
}
function button(text, action, attrs = "", style = "secondary") {
  return `<button class="${style}" data-action="${action}" ${attrs}>${text}</button>`;
}
function heading(title, description, actions = "") {
  if (!description && !actions) return "";
  return `<div class="page-heading">${description ? `<p>${description}</p>` : ""}<div class="button-row" role="group" aria-label="${esc(title)} actions">${actions}</div></div>`;
}
function stat(title, value, note, name) {
  return `<div class="stat"><div class="stat-top"><span class="stat-label">${title}</span>${icon(name)}</div><div class="stat-value">${state.workspace ? esc(value) : "—"}</div><div class="stat-note">${note}</div></div>`;
}
function empty(title, copy, action = "", name = "models") {
  return `<div class="empty"><span class="empty-icon">${icon(name)}</span><h3>${title}</h3>${copy ? `<p>${copy}</p>` : ""}${action}</div>`;
}
function panel(title, content, action = "", count) {
  return `<section class="panel"><div class="panel-head"><h3>${title}${count === undefined ? "" : `<span class="count">${count}</span>`}</h3>${action}</div>${content}</section>`;
}
function date(value) {
  if (!value) return "—";
  const d = new Date(value);
  return Number.isNaN(d.getTime())
    ? "—"
    : d.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}
function timestamp(value) {
  return value ? new Date(value).toLocaleString() : "—";
}
function filtered(items, getText) {
  const needle = state.filter.toLowerCase();
  return items.filter((x) => getText(x).toLowerCase().includes(needle));
}
function plansOf(kind) {
  return state.plans.filter((p) => p.spec.kind === kind);
}
function filterControl(placeholder) {
  return `<label class="sr-only" for="table-filter">${placeholder}</label><input id="table-filter" class="filter-input" type="search" placeholder="${placeholder}" value="${esc(state.filter)}" />`;
}
function planTable(plans, showKind = false) {
  if (!plans.length && state.page === "training" && !state.filter)
    return '<p class="panel-body muted">No compute job plans yet. Resume a learning draft and connect compute when ready.</p>';
  if (!plans.length)
    return empty(
      state.filter ? "No matching plans" : "No plans yet",
      state.filter
        ? "Try another name or ID."
        : "Create a plan to review its configuration and Kubernetes resources.",
      state.filter
        ? ""
        : button(
            "Create plan",
            "new-plan",
            `data-kind="${state.page === "training" ? "training" : state.page === "evals" ? "evaluation" : "model"}"`,
          ),
    );
  return `<div class="table-wrap"><table><thead><tr><th>Name</th>${showKind ? "<th>Type</th>" : ""}<th>State</th><th>Created</th><th></th></tr></thead><tbody>${plans.map((p) => `<tr><td><button class="row-button" data-action="plan" data-id="${p.id}">${esc(p.spec.name)}</button><small class="mono">${short(p.id)}</small></td>${showKind ? `<td>${esc(p.spec.kind)}</td>` : ""}<td>${badge(p.status)}</td><td>${date(p.created_at)}</td><td>${button("Open", "plan", `data-id="${p.id}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`;
}
function artifactTable(items) {
  if (!items.length)
    return empty(
      state.filter
        ? "No matching records"
        : state.dataTab === "datasets"
          ? "No datasets yet"
          : "No sources yet",
      state.filter
        ? "Try another name or ID."
        : state.dataTab === "datasets"
          ? "Select source snapshots and map the fields to create a dataset."
          : "Import a CSV or JSONL export, or load the sample dataset.",
      state.filter
        ? ""
        : button(
            state.dataTab === "datasets" ? "Build dataset" : "Import source",
            state.dataTab === "datasets" ? "build" : "import",
          ),
      "data",
    );
  return `<div class="table-wrap"><table class="console-record-table"><thead><tr><th>Name</th><th>${state.dataTab === "datasets" ? "Train / dev / test" : "Type"}</th><th>${state.dataTab === "datasets" ? "Metric" : "Records"}</th><th>Origin</th><th></th></tr></thead><tbody>${items.map((a) => `<tr><td><button class="row-button" data-action="artifact" data-kind="${a.kind}" data-id="${a.id}">${esc(a.name)}</button><small>${esc(a.project)} · <span class="mono">${short(a.id)}</span></small></td><td data-label="${state.dataTab === "datasets" ? "Train / dev / test" : "Type"}">${a.kind === "datasets" ? `${a.counts.train} / ${a.counts.dev} / ${a.counts.test}` : esc(a.source_kind?.replace("erp_", "").toUpperCase())}</td><td data-label="${state.dataTab === "datasets" ? "Metric" : "Records"}">${a.kind === "datasets" ? esc(labelStatus(a.metric)) : esc(Object.values(a.counts || {}).reduce((n, v) => n + v, 0))}</td><td data-label="Origin">${badge(a.evidence_kind)}</td><td class="record-actions">${button("Open", "artifact", `data-kind="${a.kind}" data-id="${a.id}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`;
}
function readiness() {
  const w = state.workspace;
  return `<dl class="status-list"><div><dt>Cluster context</dt><dd>${badge(!w ? "unknown" : w.cluster_configured ? "Configured" : "Not configured")}</dd></div><div><dt>Cluster writes</dt><dd>${badge(!w ? "unknown" : w.apply_enabled ? "Enabled" : "Disabled")}</dd></div><div><dt>Network policy</dt><dd>${badge(!w ? "unknown" : w.network_policy_verified ? "Operator attested" : "Not attested")}</dd></div></dl>`;
}
function overview() {
  const drafts = state.trainingDrafts.items, runs = state.managed.items;
  const recorded = state.trainingRecords?.items || [];
  const catalog = state.managed.catalog;
  const endpoints = state.endpoints.filter(e => e.enabled);
  const reviews = state.corrections.filter(c => c.status === "pending");
  const trainingStatus = state.managed.error ? "Check failed" : !catalog ? "Not checked"
    : !catalog.available ? "Not configured" : catalog.execution === "local-qualification"
      ? "Local test only" : "Connected";
  const reports = state.reports.length + state.environmentReports.length;
  const recent = runs.length ? managedRunTable(runs.slice(0, 5)) : drafts.length ? trainingDraftTable()
    : empty("Start your first model", "Add examples, choose a base model and set a budget.",
      button("New draft", "training-draft-new", "", "primary"), "training");
  return heading("Overview", "", button("Add training data", "import", "", "primary")) +
    `<div class="stats">${stat("Datasets", art("datasets").length, `${state.environments.items.length} workflow ${state.environments.items.length === 1 ? "environment" : "environments"}`, "data")}${stat("Training runs", state.managed.error ? "—" : runs.length, `${recorded.length} recorded · ${drafts.length} saved ${drafts.length === 1 ? "draft" : "drafts"}`, "training")}${stat("Evaluations", reports, "Saved comparison reports", "evals")}${stat("Inference", endpoints.length, "Enabled endpoints · checked on request", "inference")}</div>` +
    `<div class="quick-actions">${[
      ["data", "Prepare data", "Import examples or reviewed work", "page", 'data-id="data"'],
      ["training", "Train a model", "Resume a draft or start a run", "page", 'data-id="training"'],
      ["inference", "Try inference", "Send a prompt or use the API", "page", 'data-id="inference"'],
    ].map(([i, t, d, a, attr]) => `<button class="quick-action" data-action="${a}" ${attr}><span>${icon(i)}</span><span><strong>${t}</strong><small>${d}</small></span><span class="arrow">${icon("arrow")}</span></button>`).join("")}</div>` +
    (recorded.length ? panel("Recorded cloud training", recordedTrainingTable(recorded.slice(0, 5)), button("View recorded runs", "recorded-browse", "", "text-button")) : "") +
    `<div class="two-col"><div>${panel(runs.length ? "Training runs" : drafts.length ? "Continue a draft" : "Training", recent, '<button class="text-button" data-page="training">View training</button>')}</div><div>${panel("Workspace status", `<div class="panel-body"><dl class="status-list"><div><dt>Managed training</dt><dd>${badge(trainingStatus, !state.managed.error && catalog?.available && catalog.execution !== "local-qualification" ? "good" : "")}</dd></div><div><dt>Inference</dt><dd>${badge(`${endpoints.length} enabled`)}</dd></div><div><dt>Pending reviews</dt><dd>${reviews.length}</dd></div></dl>${!catalog?.available || state.managed.error ? `<p class="hint">${esc(state.managed.error || catalog?.reason || "Training readiness has not been checked.")}</p>` : ""}<div class="button-row">${button("Training setup", "page", 'data-id="deployment"', "text-button")}${button("Reviews", "page", 'data-id="reviews"', "text-button")}</div></div>`)}${panel("Evaluate before release", `<div class="panel-body"><p class="hint">Compare task completion, latency and cost on the same held-out examples.</p>${button("Compare models", "page", 'data-id="evals"', "text-button")}</div>`)}</div></div>`;
}
function dataPage() { return consoleDataPage(); }

function workloadPage(kind) {
  if (kind === "training") return managedTrainingPage();
  if (kind === "evaluation") return consoleEvaluationPage();
  return heading("Models", "Serving plans", button(`${icon("plus")} New serving plan`, "new-plan", 'data-kind="model"', "primary")) +
    `<div class="toolbar"><span class="muted">${plansOf("model").length} serving plans</span>${filterControl("Filter by name, model or ID")}</div><div class="panel" id="filtered-table">${planTable(filtered(plansOf("model"), p => `${p.spec.name} ${p.id} ${p.status}`))}</div>`;
}

function reviewTable() {
  if (state.reviewTab === "capabilities") {
    const items = filtered(
      state.capabilities,
      (c) => `${c.content.name} ${c.content.workflow} ${c.id}`,
    );
    return items.length
      ? `<div class="table-wrap"><table><thead><tr><th>Lesson set</th><th>Version</th><th>Lessons</th><th>State</th><th></th></tr></thead><tbody>${items.map((c) => `<tr><td><button class="row-button" data-action="capability" data-id="${c.id}">${esc(c.content.name)}</button><small>${esc(c.content.workflow)}</small></td><td>v${c.content.version}</td><td>${c.content.lessons.length}</td><td>${badge(c.status)}</td><td>${button("Open", "capability", `data-id="${c.id}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`
      : empty(
          state.filter ? "No matching lesson sets" : "No lesson sets yet",
          "Build a version from approved corrections.",
          button("Build lesson set", "build-capability"),
          "reviews",
        );
  }
  const items = filtered(
    state.corrections,
    (c) => `${c.content.lesson_key} ${c.content.workflow} ${c.id} ${c.status}`,
  );
  return items.length
    ? `<div class="table-wrap"><table><thead><tr><th>Correction</th><th>Submitted by</th><th>State</th><th>Created</th><th></th></tr></thead><tbody>${items.map((c) => `<tr><td><button class="row-button" data-action="correction" data-id="${c.id}">${esc(c.content.lesson_key)}</button><small>${esc(c.content.workflow)} · ${short(c.id)}</small></td><td>${esc(c.content.submitted_by)}</td><td>${badge(c.status)}</td><td>${date(c.created_at)}</td><td>${button(c.status === "pending" ? "Review" : "Open", "correction", `data-id="${c.id}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`
    : empty(
        state.filter ? "No matching corrections" : "No corrections yet",
        "Record an incorrect answer, the corrected answer and when the correction applies.",
        button("Record correction", "new-correction"),
        "reviews",
      );
}
function reviewsPage() {
  return (
    heading(
      "Reviews",
      "Review corrections and manage versioned lesson sets.",
      button("Build lesson set", "build-capability") +
        button(
          `${icon("plus")} Record correction`,
          "new-correction",
          "",
          "primary",
        ),
    ) +
    `<div class="toolbar"><div class="tabs" aria-label="Review view"><button data-review-tab="corrections" class="${state.reviewTab === "corrections" ? "active" : ""}" aria-pressed="${state.reviewTab === "corrections"}">Corrections <span class="count">${state.corrections.length}</span></button><button data-review-tab="capabilities" class="${state.reviewTab === "capabilities" ? "active" : ""}" aria-pressed="${state.reviewTab === "capabilities"}">Lesson sets <span class="count">${state.capabilities.length}</span></button></div>${filterControl("Filter by name, workflow or ID")}</div><div class="panel" id="filtered-table">${reviewTable()}</div><p class="inline-note">Showing up to 200 corrections and 200 lesson sets. Reviewer identities are operator declarations.</p>`
  );
}
function reportTable(reports) {
  if (!reports.length)
    return empty(
      "No comparison reports",
      "Run a paired comparison with the CLI. Saved reports are available here for review.",
      button("Comparison command", "compare-help"),
      "evals",
    );
  return `<div class="table-wrap"><table><thead><tr><th>Report</th><th>Models</th><th>Origin</th><th>Gate</th><th></th></tr></thead><tbody>${reports.map((r) => `<tr><td><button class="row-button mono" data-action="report" data-id="${r.id}">${short(r.id)}</button><small>${date(r.created_at)}</small></td><td>${Object.keys(r.targets).length}</td><td>${badge(r.evidence_kind)} <small>${esc(r.transport === "fixture" ? "Simulated" : r.transport)}</small></td><td>${badge(r.gate_passed ? "passed" : "blocked")}</td><td>${button("View report", "report", `data-id="${r.id}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`;
}
function deploymentPage() {
  return (
    heading(
      "Deployment",
      "Review cluster configuration, workload state and release gates.",
      button("Check cluster", "cluster-check") +
        button("Add compute setup", "new-profile", "", "primary"),
    ) +
    panel(
      "Compute setups",
      `<div class="panel-body"><p>Configure images and storage once. Reuse them when creating a training, evaluation or serving plan.</p>${state.profiles.length ? state.profiles.map((p) => `<div class="file-row"><div><strong>${esc(p.content.name)}</strong><small>${esc(p.content.context)} · ${esc(p.content.storage_class)}</small></div>${badge("not verified")}</div>`).join("") : '<p class="hint">Set FARADAY_KUBE_CONTEXT on your operator host, then add a setup. Credentials stay on that host.</p>'}<div id="cluster-output" aria-live="polite"></div></div>`,
    ) +
    `<div class="two-col equal">${panel("Instance configuration", `<div class="panel-body">${readiness()}<p class="inline-note">These settings do not verify GPU availability, storage, TLS or network isolation.</p></div>`)}${panel("Workload controls", '<div class="panel-body"><h3>Review → approve → submit</h3><p class="muted">Open a plan to inspect its manifest, approve its digest and submit it to the configured cluster. Status and results are fetched on request.</p><p class="muted">Release checks report eligibility. They do not switch production traffic.</p><button class="text-button" data-page="developer">Setup commands</button></div>')}</div>${panel("All plans", planTable(state.plans, true), "", state.plans.length)}`
  );
}
const snippets = {
  inference:
    "uv run faraday inference register endpoint.json\nuv run faraday inference ask my-model --input-file prompt.txt --dry-run\nuv run faraday inference ask my-model --input-file prompt.txt\nuv run faraday inference requests",
  quickstart: "uv sync --locked --dev\nuv run faraday studio",
  learningDraft:
    "uv run faraday train draft examples/training-draft.yaml\nuv run faraday train list\nuv run faraday train show DRAFT_UUID\nuv run faraday train update DRAFT_UUID choices.json --expected-digest DRAFT_DIGEST\nuv run faraday train plan DRAFT_UUID compute.json --expected-digest DRAFT_DIGEST",
  sources:
    "uv run faraday data snapshot source.yaml\nuv run faraday data build dataset.yaml\nuv run faraday data verify datasets DATASET_SHA256",
  compare:
    "uv run faraday learn compare CAPABILITY_ID \\\n  suite.yaml targets.json --dry-run --max-requests 200\n\n# Review the preview, then use its plan_digest\nuv run faraday learn compare CAPABILITY_ID \\\n  suite.yaml targets.json --max-requests 200 \\\n  --approved-plan PLAN_DIGEST\nuv run faraday learn report REPORT_ID",
  benchmark:
    "uv run faraday learn benchmark CAPABILITY_ID \\\n  suite.yaml targets.json --concurrency 2 --repetitions 3 \\\n  --max-requests 200 --dry-run\n\n# Review the preview, then use its plan_digest\nuv run faraday learn benchmark CAPABILITY_ID \\\n  suite.yaml targets.json --concurrency 2 --repetitions 3 \\\n  --max-requests 200 --approved-plan PLAN_DIGEST\n\n# Ctrl-C stops new requests and saves partial results.\nuv run faraday learn load-report RUN_ID",
  checks:
    "uv run faraday dataset-check train.sft.jsonl --kind sft\nuv run faraday leakage-check train.sft.jsonl test.eval.jsonl\nuv run faraday feedback-prepare feedback.jsonl approved.sft.jsonl",
  export:
    'uv run faraday learn export CAPABILITY_ID ./export\npython3 ./export/runtime.py --workflow WORKFLOW \\\n  --scope \'{"site":"plant-a"}\'',
  api:
    'curl -H "Authorization: Bearer $FARADAY_API_TOKEN" \\\n  ' +
    location.origin +
    "/v1/plans",
};
function codeCard(title, key, description) {
  return `<div class="card"><div class="code-header"><h3>${title}</h3>${button("Copy", "copy", `data-key="${key}"`, "text-button")}</div><p>${description}</p><pre class="code">${esc(snippets[key])}</pre></div>`;
}
function developerPage() {
  return (
    heading(
      "Developer tools",
      "",
      button("Try inference", "page", 'data-id="inference"') +
        button("Connect an application", "trace-key-create") +
        button("Set up model providers", "provider-setup") +
        '<a class="secondary" href="/docs" target="_blank" rel="noreferrer">API reference ↗</a>',
    ) +
    apiExamplesPanel() +
    `<section class="trace-link-card"><div><h3>Trace integrations</h3></div><div class="button-row">${button("Connect services", "trace-linked-help")}${button("Use OpenTelemetry", "trace-otel-help")}</div></section>` +
    traceCredentialsPanel() +
    `<div class="two-col equal"><div>${codeCard("Start Studio", "quickstart", "Set FARADAY_API_TOKEN before starting the server.")}${codeCard("Import local sources", "sources", "Git, documents and ERP exports.")}${codeCard("Save learning choices", "learningDraft", "Save and resume a draft from Studio, the CLI or API.")}${codeCard("Check local datasets", "checks", "Validate records, detect prompt overlap and prepare approved feedback.")}</div><div>${codeCard("Run inference", "inference", "Preview and send requests to a registered endpoint.")}${codeCard("Compare model endpoints", "compare", "Set credentials on the CLI host. Preview destinations and request limits before approving the comparison.")}${codeCard("Export a lesson set", "export", "The export includes a standalone runtime, reviewed examples and file hashes.")}${codeCard("Use the API", "api", "Use an instance token for API requests.")}</div></div>`
  );
}
function render() {
  if (!names[state.page]) state.page = "overview";
  $("#page-name").textContent = names[state.page];
  $("#data-count").textContent = state.workspace ? art("snapshots").length : "";
  $("#review-count").textContent = state.workspace ? state.corrections.filter(
    (c) => c.status === "pending",
  ).length : "";
  $("#workspace-name").textContent = state.workspace?.tenant || "Workspace";
  $("#workspace-mode").textContent = state.workspace ? "" : "Not connected";
  $("#workspace-mode").hidden = !!state.workspace;
  $("#connection").textContent = state.workspace
    ? state.session?.email || "Connected"
    : state.checkingSession || state.reopeningSession
      ? "Connecting…"
      : "Not connected";
  $("#connection").title = state.session?.email
    ? `Signed in as ${state.session.email} · Operator`
    : "";
  $("#signout-identity").textContent = state.session?.email
    ? `Signed in as ${state.session.email}`
    : "";
  $("#connection").className =
    "connection" + (state.workspace ? " connected" : "");
  $("#connect").textContent = state.session
    ? "Sign out"
    : state.token
      ? "Disconnect"
      : state.sessionIssue
        ? "Sign in again"
        : state.connectionIssue
          ? "Retry connection"
          : "Connect";
  $("#connect").disabled = (state.checkingSession || state.reopeningSession) && !state.session;
  $("#refresh").disabled = !state.workspace;
  $("#updated").textContent = state.updated
    ? `Updated ${new Date(state.updated).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`
    : "No data loaded";
  document.querySelectorAll("nav [data-page]").forEach((b) => {
    b.classList.toggle("active", b.dataset.page === state.page);
    if (b.dataset.page === state.page) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  });
  if (!state.workspace) {
    $("#main").innerHTML = workspaceGate();
    syncTraceWatch();
    syncManagedPolling();
    return;
  }
  const errors = state.workspace?.errors.length
    ? `<div class="alert-box">${state.workspace.errors.length} artifacts failed integrity checks. Inspect the local store before using them.</div>`
    : "";
  const limited = state.workspace?.truncated
    ? '<div class="alert-box">Showing the first 200 artifacts. Use the CLI to inspect additional versions.</div>'
    : "";
  $("#main").innerHTML =
    errors +
    limited +
    {
      overview,
      data: dataPage,
      environments: environmentsPage,
      traces: tracesPage,
      training: () => workloadPage("training"),
      evals: () => workloadPage("evaluation"),
      models: modelInventoryPage,
      inference: inferencePage,
      reviews: reviewsPage,
      deployment: deploymentPage,
      developer: developerPage,
    }[state.page]();
  syncTraceWatch();
  syncManagedPolling();
  syncModelInventory();
}
async function refresh() {
  const epoch = state.epoch;
  const inference = state.inference;
  const inferenceVersion = inference.readVersion = (inference.readVersion || 0) + 1;
  stopTraceWatch();
  const traceRead = beginTraceRead();
  const retention = traceRetentionRequest();
  const [
    workspace,
    plans,
    trainingDrafts,
    managed,
    trainingRecords,
    corrections,
    capabilities,
    reports,
    loadTests,
    policies,
    scorecards,
    profiles,
    endpoints,
    inferenceRequests,
    inferenceAliases,
    environments,
    environmentReports,
    environmentWorker,
    traces,
    traceDelivery,
    traceRetention,
    traceCredentials,
    schema,
  ] = await Promise.all([
    api("/v1/data/workspace"),
    api("/v1/plans"),
    api("/v1/training-drafts"),
    readManagedState().catch(() => ({error: "Training runs could not be loaded. Showing the last saved state."})),
    readTrainingRecords(),
    api("/v1/learning/corrections"),
    api("/v1/learning/capabilities"),
    api("/v1/learning/reports"),
    api("/v1/learning/load-tests"),
    api("/v1/decisions/policies"),
    api("/v1/decisions/scorecards"),
    api("/v1/cluster/profiles"),
    api("/v1/inference/endpoints"),
    api("/v1/inference/requests"),
    api("/v1/inference/aliases"),
    api("/v1/environments"),
    api("/v1/environments/reports"),
    api("/v1/environments/worker").catch(() => null),
    api("/v1/traces"),
    api("/v1/inference/trace-delivery"),
    retention,
    api("/v1/trace-credentials"),
    Object.keys(state.schemas).length
      ? Promise.resolve(null)
      : api("/openapi.json"),
  ]).catch(async (error) => {
    const health = await retention;
    if (epoch === state.epoch) {
      if (state.inference === inference && inference.readVersion === inferenceVersion) {
        inference.usagePending = false;
        inference.usageError = "Usage could not be updated. Refresh usage before sending another request.";
      }
      if (currentTraceRead(traceRead)) state.traceRetention = health;
      render();
    }
    throw error;
  });
  if (epoch !== state.epoch) return;
  Object.assign(state.managed, managed);
  applyTraceRead(traceRead, {traces, traceDelivery, traceRetention, traceCredentials});
  Object.assign(state, {
    workspace,
    plans,
    trainingDrafts,
    trainingRecords,
    corrections,
    capabilities,
    reports,
    loadTests,
    policies,
    scorecards,
    profiles,
    environments,
    environmentReports,
    environmentWorker,
    updated: Date.now(),
  });
  // A slower workspace refresh must not replace post-request accounting with
  // the older allowance it read before a newer inference request completed.
  if (state.inference === inference && inference.readVersion === inferenceVersion) {
    Object.assign(state, {endpoints, inferenceRequests, inferenceAliases});
    inference.usagePending = false;
    inference.usageError = "";
  }
  if (schema) {
    state.schemas = schema.components.schemas;
    state.apiPaths = schema.paths;
  }
  render();
  if (state.page === "models" && !state.modelInventory.loading) await refreshModelInventory();
}
function navigate(page, updateHistory = true) {
  managedOpening++;
  stopManagedPolling();
  $("#detail-dialog").close();
  tracePageChanged();
  state.page = page;
  state.selected = null;
  state.filter = "";
  if (updateHistory) history.pushState(null, "", `#${page}`);
  $("#sidebar").classList.remove("open");
  $("#menu-toggle").setAttribute("aria-expanded", "false");
  render();
  if (page === "developer" && connected())
    refreshTraceData().catch(() =>
      notify("Trace refresh failed. Try refreshing again.", true),
    );
  $("#main").focus({ preventScroll: true });
  window.scrollTo({ top: 0, left: 0, behavior: "instant" });
}
function showDetail(title, label, content) {
  managedOpening++;
  stopManagedPolling();
  stopEnvironmentPolling();
  stopInferenceRecovery();
  $("#detail-title").textContent = title;
  $("#detail-label").textContent = label;
  $("#detail-content").innerHTML = content;
  if (!$("#detail-dialog").open) $("#detail-dialog").showModal();
  syncTraceWatch();
}
function kv(entries) {
  return `<dl class="detail-kv">${entries.map(([key, value]) => `<dt>${key}</dt><dd>${value}</dd>`).join("")}</dl>`;
}
function rawDetails(value, title = "Raw JSON") {
  return `<details><summary>${title}</summary><pre class="code">${esc(json(value))}</pre></details>`;
}
function eventsHTML(events) {
  return events.length
    ? events
        .map(
          (e) =>
            `<div class="event"><time>${esc(timestamp(e.at))}</time><div>${esc(labelStatus(e.action || e.event))}${e.detail ? `<p class="mono">${esc(json(e.detail))}</p>` : ""}</div>`,
        )
        .join("")
    : '<p class="muted">No events recorded.</p>';
}
function dataPermissions(manifest) {
  const policy = manifest.policy || manifest.source?.policy;
  const sources = manifest.sources || [manifest.source];
  return `<details><summary>Data permissions & sources</summary>${kv([
    ["Tenant", esc(policy.tenant)],
    ["Permitted principals", esc(policy.principals.join(", "))],
  ])}${sources.map((source) => `<div class="file-row"><div><strong>${esc(source.name)}</strong><small>Approved by ${esc(source.policy.approved_by)} · ${esc(source.policy.allowed_uses.join(", "))}</small><p class="hint">${esc(source.policy.rights_ref)}</p></div></div>`).join("")}<p class="hint">These are recorded data-use approvals. This is a trusted-operator workspace; fine-grained enterprise roles are not enabled.</p></details>`;
}
function trainingBudget(plan) {
  if (plan.spec.kind !== "training") return "";
  const budget = plan.spec.compute_budget;
  if (!budget)
    return '<p class="method-note">Add a compute budget in a new plan before submitting training. This draft can be reviewed now.</p>';
  const estimate = (budget.gpu_hourly_usd * plan.spec.timeout_seconds) / 3600;
  return `<div class="method-note"><strong>Up to $${estimate.toFixed(2)} estimated job compute · $${budget.max_compute_usd.toFixed(2)} budget</strong><p>Based on your GPU rate and job deadline. Storage, idle cluster costs and termination delays are separate.</p></div>`;
}
async function inspectArtifact(kind, id) {
  const m = await api(`/v1/data/artifacts/${kind}/${id}`);
  state.selected = { type: "artifact", kind, id, record: m };
  const counts = m.counts,
    evidence = m.evidence_kind || m.source?.evidence_kind;
  showDetail(
    m.source?.name || m.spec?.name || "Artifact",
    kind === "datasets" ? "Dataset" : "Source snapshot",
    `${badge(evidence)}${kv([
      ["ID", `<span class="mono">${esc(id)}</span>`],
      ["Project", esc((m.policy || m.source?.policy).project)],
      ...(counts
        ? [
            [
              "Train / dev / test",
              `${counts.train} / ${counts.dev} / ${counts.test}`,
            ],
            ["Group overlap", esc(m.checks.group_overlap)],
            ["Prompt overlap", esc(m.checks.normalized_prompt_overlap)],
            ["Metric", esc(labelStatus(m.spec.metric))],
          ]
        : [
            ["Records", esc(m.record_count)],
            ["Source type", esc(m.source.kind)],
          ]),
    ])}${kind === "datasets" ? `<div class="button-row">${button("Evaluate this dataset", "new-plan", `data-kind="evaluation" data-dataset="${id}"`, "primary")}${button("Train with these examples", "new-plan", `data-kind="training" data-dataset="${id}"`)}</div><p class="hint">Compare the base model first. Training can wait if it already passes.</p>` : button("Prepare these examples", "build", `data-id="${id}"`, "primary")}<div id="source-preview"></div><div class="section-title"><h3>Files</h3>${button("Verify integrity", "verify-artifact", "", "text-button")}</div>${["manifest.json", ...Object.keys(m.files)].map((name) => `<div class="file-row"><span class="mono">${esc(name)}</span>${button("Download", "download", `data-file="${esc(name)}"`, "text-button")}</div>`).join("")}${dataPermissions(m)}${rawDetails(m, "Manifest")}`,
  );
  if (kind === "snapshots") {
    const preview = await api(`/v1/data/snapshots/${id}/preview`);
    if (state.selected?.id === id && $("#source-preview"))
      $("#source-preview").innerHTML =
        `<div class="section-title"><h3>Preview</h3></div>${previewTable(preview)}`;
  }
}
async function inspectPlan(id) {
  const p = await api(`/v1/plans/${id}`);
  state.selected = { type: "plan", id, record: p };
  const writable = state.workspace?.apply_enabled;
  const sourceDisabled = sourceUseDisabled(p.source_eligibility);
  showDetail(
    p.spec.name,
    `${p.spec.kind} plan`,
    `${badge(p.status)}${sourcePermissionNote(p.source_eligibility)}${learningDraftPlanProvenance(p)}${trainingBudget(p)}${kv([["Plan ID", `<span class="mono">${p.id}</span>`], ["Cluster context", esc(p.target_context || "Not configured")], ["Namespace", `<span class="mono">${esc(p.namespace)}</span>`], ["Digest", `<span class="mono">${p.digest}</span>`], ["Created", esc(timestamp(p.created_at))], ...(p.endpoint ? [["Planned endpoint", `<span class="mono">${esc(p.endpoint)}</span>`]] : [])])}<div class="button-row">${button("Check live status", "observe-plan")}${p.spec.kind === "evaluation" ? button("Collect results", "results-plan") : ""}${button("Audit trail", "events-plan")}${button("Download YAML", "yaml-plan", sourceDisabled)}${button("Foundation YAML", "foundation-plan")}${button("Prepare storage", "prepare-plan")}${p.spec.kind === "training" && p.provenance?.source ? button("Stage inputs", "training-inputs", sourceDisabled, "primary") : ""}</div><div id="plan-output" class="detail-section" aria-live="polite"></div><details><summary>Configuration</summary><pre class="code">${esc(json(p.spec))}</pre></details><details><summary>Kubernetes manifest (${p.manifests.length} resources)</summary><pre class="code">${esc(json(p.manifests))}</pre></details><div class="detail-actions">${p.status === "draft" ? button("Review and approve", "approve-plan", sourceDisabled, "primary") : ""}${p.status === "approved" ? button("Submit to cluster", "apply-plan", sourceDisabled || (writable ? "" : 'disabled title="Cluster writes are disabled"'), "primary") : ""}${button("Delete namespace", "delete-plan", writable ? "" : 'disabled title="Cluster writes are disabled"', "danger")}</div>${!writable ? '<p class="inline-note">Cluster writes are disabled on this instance. Approval saves a decision; it does not start the workload.</p>' : ""}`,
  );
}
async function showTrainingInputs() {
  const id = state.selected.id, epoch = state.epoch;
  const r = await api(`/v1/plans/${id}/training-inputs`);
  if (state.epoch !== epoch || state.selected?.id !== id || !$("#plan-output")) return;
  const reward = r.volumes.some((v) => v.role === "reward");
  const args = [r.filename, `--expected-plan-digest ${r.plan_digest}`, "--model-volume /mnt/model", "--data-volume /mnt/data"];
  if (reward) args.push("--reward-volume /mnt/reward");
  if (!r.model_sha256) args.push("--model-digest MODEL_SHA256");
  const common = args.join(" \\\n  ");
  const stage = `faraday train stage ${common} \\\n  --model-source /approved/model${reward ? " \\\n  --reward-source /approved/reward" : ""}`;
  const verify = `faraday train verify-inputs ${common}`;
  showDetail("Prepare training inputs", state.selected.record.spec.name, `
    <div class="section-title">${badge("local staging")}${button("Back to job plan", "plan", `data-id="${esc(id)}"`, "text-button")}</div>
    <p class="muted">Use mounted volumes on your private staging host. Faraday copies the selected model and training partition into the paths this job expects.</p>
    <div class="learning-progress input-progress">
      <div><span class="eyebrow">01 · Download</span><h3>Training data only</h3><p>${r.source.counts.train.toLocaleString()} examples · ${esc(r.source.evidence_kind)}</p><small>Development and test examples stay out of this package.</small></div>
      <div><span class="eyebrow">02 · Copy</span><h3>${r.model_sha256 ? "Model hash pinned" : "Pin your model first"}</h3><p>${r.model_sha256 ? "Every file must match the snapshot in this plan." : "Inspect the model locally, then add its hash to a new job plan."}</p><small>Existing matching files are reused. Different files are never overwritten.</small></div>
      <div><span class="eyebrow">03 · Verify</span><h3>Check mounted inputs</h3><p>Recheck the files before submitting.</p><small>Local verification does not establish cluster readiness.</small></div>
    </div>
    <div class="button-row">${button("Download training inputs", "download-training-inputs", "", "primary")}</div>
    ${!r.model_sha256 ? '<div class="method-note"><strong>This plan does not pin a model snapshot.</strong><p>Run <code>faraday train inspect-model /approved/model</code>. Add the returned hash as <code>base_model_sha256</code> in a new job plan for runtime verification. For local staging with this plan, replace <code>MODEL_SHA256</code> below.</p></div>' : ""}
    <div class="section-title"><h3>Mount these volumes</h3></div><div class="table-wrap"><table class="input-volumes"><thead><tr><th>Input</th><th>Volume</th><th>Path inside the job</th></tr></thead><tbody>${r.volumes.map((v) => `<tr><td>${esc(labelStatus(v.role))}</td><td><code>${esc(v.pvc)}</code></td><td><code>${esc(v.path)}</code></td></tr>`).join("")}</tbody></table></div>
    <p class="hint">Replace /mnt/model and /mnt/data with the volume roots on your staging host${reward ? ", and /mnt/reward with the reward volume" : ""}. Run as the workload user or grant UID/GID 10000 read access. Keep the separate output volume writable.</p>
    <div class="section-title"><h3>Copy and verify</h3></div><pre class="code">${esc(stage)}</pre>
    <details><summary>Recheck without copying</summary><pre class="code">${esc(verify)}</pre></details>
    <p class="inline-note">The package contains private training data. Apply its source retention policy to downloaded and staged copies. No volume is created and no job is started by downloading it.</p>`);
  $("#detail-dialog").scrollTop = 0;
}
async function inspectCorrection(id) {
  const c = await api(`/v1/learning/corrections/${id}`);
  state.selected = { type: "correction", id, record: c };
  showDetail(
    c.content.lesson_key,
    "Correction",
    `${badge(c.status)}${kv([
      ["Workflow", esc(c.content.workflow)],
      ["Scope", `<span class="mono">${esc(json(c.content.scope))}</span>`],
      ["Input", esc(c.content.input)],
      ["Source", esc(c.content.source_ref)],
      ["Submitted by", esc(c.content.submitted_by)],
      ["Digest", `<span class="mono">${c.digest}</span>`],
    ])}<div class="diff-grid"><div><h3>Original answer</h3><pre>${esc(c.content.original_output)}</pre></div><div><h3>Corrected answer</h3><pre>${esc(c.content.corrected_output)}</pre></div></div><div class="detail-section"><h3>Lesson</h3><p class="muted">${esc(c.content.lesson)}</p><h3>Reason</h3><p class="muted">${esc(c.content.reason)}</p></div>${
      c.review
        ? kv([
            ["Reviewer", esc(c.review.reviewer)],
            ["Decision", esc(c.review.decision)],
            ["Note", esc(c.review.note || "—")],
          ])
        : ""
    }<div class="detail-actions">${c.status === "pending" ? button("Approve correction", "review-correction", 'data-decision="approve"', "primary") + button("Reject correction", "review-correction", 'data-decision="reject"', "danger") : ""}${button("Audit trail", "events-learning")}</div><div id="learning-output" class="detail-section"></div>${rawDetails(c)}`,
  );
}
async function inspectCapability(id) {
  const c = await api(`/v1/learning/capabilities/${id}`);
  state.selected = { type: "capability", id, record: c };
  const reports = state.reports.filter((r) => r.capability_id === id);
  showDetail(
    c.content.name,
    `Lesson set · version ${c.content.version}`,
    `${badge(c.status)}${kv([
      ["Workflow", esc(c.content.workflow)],
      ["Digest", `<span class="mono">${c.digest}</span>`],
      ["Created", esc(timestamp(c.content.created_at))],
      ["Lessons", c.content.lessons.length],
    ])}<div class="button-row">${button("Download bundle", "export-capability")}${button("Preview scope", "preview-capability")}${button("Resolve active context", "active-context")}${button("Compare models", "compare-help", `data-id="${id}"`)}${button("Audit trail", "events-learning")}</div><div id="learning-output" class="detail-section" aria-live="polite"></div><div class="section-title"><h3>Reviewed lessons</h3></div>${c.content.lessons.map((l) => `<div class="card"><h3>${esc(l.key)}</h3><p>${esc(l.lesson)}</p><span class="mono">${esc(json(l.scope))}</span><p class="inline-note">Source: ${esc(l.source_ref)} · Reviewed by ${esc(l.review.reviewer)}</p></div>`).join("")}<div class="section-title"><h3>Comparison reports</h3></div>${reportTable(reports)}<div class="detail-actions">${c.status === "draft" ? button("Activate version", "activate-capability", "", "primary") : ""}${c.status === "active" ? button("Withdraw version", "deactivate-capability", "", "danger") : ""}</div><p class="inline-note">Activation requires a passing HTTP comparison on customer-labeled data. It updates scoped guidance, not model traffic.</p>${rawDetails(c)}`,
  );
}
async function inspectReport(id) {
  const r = await api(`/v1/learning/reports/${id}`);
  state.selected = { type: "report", id, record: r };
  const targetRows = Object.entries(r.targets)
    .map(
      ([name, t]) =>
        `<tr><td>${esc(name)}<small>${esc(t.model)}</small></td><td>${(t.baseline.score * 100).toFixed(1)}%</td><td>${(t.with_lessons.score * 100).toFixed(1)}%</td><td>${t.score_gain >= 0 ? "+" : ""}${(t.score_gain * 100).toFixed(1)} pp</td><td>${badge(t.gate_passed ? "passed" : "blocked")}</td></tr>`,
    )
    .join("");
  showDetail(
    `Comparison ${short(id)}`,
    "Evaluation report",
    `<div class="button-row">${badge(r.gate_passed ? "passed" : "blocked")}${badge(r.evidence_kind)}${badge(r.transport === "fixture" ? "Simulated" : r.transport)}</div>${r.transport === "fixture" ? '<p class="alert-box">This report uses simulated answers. It does not measure a real model and cannot activate guidance.</p>' : ""}${kv(
      [
        ["Report ID", `<span class="mono">${id}</span>`],
        ["Created", esc(timestamp(r.created_at))],
        ["Minimum score", `${r.thresholds.min_score * 100}%`],
        ["Activation eligible", r.activation_eligible ? "Yes" : "No"],
      ],
    )}<div class="table-wrap"><table><thead><tr><th>Model</th><th>Baseline</th><th>With lessons</th><th>Change</th><th>Gate</th></tr></thead><tbody>${targetRows}</tbody></table></div>${Object.entries(
      r.targets,
    )
      .map(
        ([n, t]) =>
          `<div class="detail-section"><h3>${esc(n)}</h3><p class="muted">${esc(t.gate_reasons.length ? t.gate_reasons.join(", ") : "All configured gates passed.")}</p><p class="inline-note">With lessons: ${t.with_lessons.errors} errors · p95 ${t.with_lessons.latency_ms.p95} ms · ${t.with_lessons.tokens.prompt + t.with_lessons.tokens.completion} tokens</p></div>`,
      )
      .join(
        "",
      )}<p class="inline-note">${esc(r.coverage.gate_reasons.join(", "))}</p><div class="button-row">${button("Compare quality & cost", "assess", "", "primary")}${button("Download report", "download-report")}</div>${rawDetails(r, "Complete report and per-case results")}`,
  );
}
function field(f) {
  const value = f.value ?? "",
    attrs = `name="${esc(f.name)}" aria-label="${esc(f.label)}" ${f.required ? "required" : ""} ${f.readonly ? "readonly" : ""}`;
  let input;
  if (f.type === "checkbox")
    return `<label class="check-label"><input type="checkbox" ${attrs} ${value ? "checked" : ""} />${esc(f.label)}</label>`;
  if (f.type === "choices")
    return `<fieldset><legend>${esc(f.label)}</legend><div class="choice-list">${f.options.map((o) => `<label class="check-label"><input type="checkbox" name="${esc(f.name)}" value="${esc(o.value)}" ${Array.isArray(value) && value.includes(o.value) ? "checked" : ""} />${esc(o.label)}</label>`).join("")}</div></fieldset>`;
  if (f.options)
    input = `<select ${attrs}>${f.options
      .map((o) => {
        const v = typeof o === "string" ? o : o.value;
        return `<option value="${esc(v)}" ${String(v) === String(value) ? "selected" : ""}>${esc(typeof o === "string" ? labelStatus(o) : o.label)}</option>`;
      })
      .join("")}</select>`;
  else if (f.type === "textarea" || f.type === "json")
    input = `<textarea ${attrs} rows="${f.rows || 4}" spellcheck="false" ${f.maxLength ? `maxlength="${f.maxLength}"` : ""} placeholder="${esc(f.placeholder || "")}">${esc(typeof value === "object" ? json(value) : value)}</textarea>`;
  else
    input = `<input ${attrs} type="${f.type || "text"}" value="${esc(value)}" placeholder="${esc(f.placeholder || "")}" ${f.min !== undefined ? `min="${f.min}"` : ""} ${f.max !== undefined ? `max="${f.max}"` : ""} ${f.step !== undefined ? `step="${f.step}"` : ""} ${f.pattern ? `pattern="${esc(f.pattern)}"` : ""} ${f.maxLength ? `maxlength="${f.maxLength}"` : ""} />`;
  return `<label>${esc(f.label)}${!f.required ? '<span class="optional">Optional</span>' : ""}${input}${f.hint ? `<span class="hint">${esc(f.hint)}</span>` : ""}</label>`;
}
function parseFields(form, fields) {
  const fd = new FormData(form),
    result = {};
  for (const f of fields) {
    if (form.elements.namedItem(f.name)?.disabled) continue;
    if (f.type === "choices") {
      result[f.name] = fd.getAll(f.name);
      continue;
    }
    const value = fd.get(f.name);
    if (f.type === "checkbox") {
      result[f.name] = Boolean(value);
      continue;
    }
    if ((value === null || value === "") && !f.required) continue;
    if (f.type === "json") {
      try {
        result[f.name] = JSON.parse(value);
      } catch {
        throw new Error(`${f.label} must contain valid JSON.`);
      }
    } else result[f.name] = f.type === "number" ? Number(value) : value;
  }
  return result;
}
function openForm(
  title,
  description,
  fields,
  label,
  onSubmit,
  { danger = false, extra = "", advancedLabel = "Advanced settings", advancedOpen = false } = {},
) {
  if (!requireConnection()) return;
  managedOpening++;
  const form = $("#action-form");
  delete form.dataset.planKind;
  delete form.dataset.trainingMethod;
  delete form.dataset.learningDraft;
  delete form.dataset.managedRun;
  delete form.dataset.managedDraftMethod;
  delete form.dataset.workflowCost;
  delete form.dataset.workflowEvaluation;
  stopManagedPolling();
  delete form.dataset.providerSetup;
  delete form.dataset.inferenceSetup;
  delete form.dataset.traceCapture;
  delete form.dataset.traceCredential;
  form.reset();
  form.querySelector(".form-error").textContent = "";
  $("#action-title").textContent = title;
  $("#action-description").textContent = description;
  const regular = fields.filter((f) => !f.advanced),
    advanced = fields.filter((f) => f.advanced);
  $("#action-fields").innerHTML =
    extra +
    regular.map(field).join("") +
    (advanced.length
      ? `<details${advancedOpen ? " open" : ""}><summary>${esc(advancedLabel)}</summary>${advanced.map(field).join("")}</details>`
      : "");
  $("#action-submit").textContent = label;
  $("#action-submit").disabled = false;
  $("#action-submit").className = danger ? "danger" : "primary";
  submitAction = async () => onSubmit(parseFields(form, fields));
  if (!$("#action-dialog").open) $("#action-dialog").showModal();
  syncTraceWatch();
}
const slugField = (name, label, value = "") => ({
  name,
  label,
  value,
  required: true,
  pattern: "[a-z][a-z0-9-]{0,62}",
});
const scopeField = {
  name: "scope",
  label: "Scope",
  type: "json",
  value: {},
  required: true,
  hint: 'Explicit key/value pairs, for example {"site":"plant-a"}. No wildcards.',
};
const reviewerField = {
  name: "reviewer",
  label: "Reviewer",
  required: true,
  maxLength: 160,
};
const confirmation = (label) => ({
  name: "confirmed",
  label,
  type: "checkbox",
  required: true,
});
const trainingOptions = {
  sft: {
    title: "Learn from examples · SFT",
    short: "Examples",
    text: "Start here. Teach a model using inputs and your best answers.",
    file: "train.sft.jsonl",
  },
  sft_env: {
    title: "Learn a workflow · SFT",
    short: "Workflow examples",
    text: "Teach the model which tool to call and how to finish the task using reviewed workflow recordings. Start here before workflow RL.",
    file: "train.grpo.jsonl",
  },
  dpo: {
    title: "Learn preferences · DPO",
    short: "Preferences",
    text: "Use preferred and rejected answers. No separate reward model is needed.",
    file: "train.dpo.jsonl",
  },
  reward: {
    title: "Train a reward model",
    short: "Reward model",
    text: "Learn a scoring model from reviewed preference pairs. This is the first stage of RLHF.",
    file: "train.dpo.jsonl",
  },
  grpo: {
    title: "Improve with rewards · GRPO",
    short: "RLHF",
    text: "Generate answers and improve against your trained reward model. Human feedback provenance is required to label a run RLHF.",
    file: "train.rl.jsonl",
  },
  grpo_env: {
    title: "Practice a workflow · RL",
    short: "Workflow RL",
    text: "Practice recorded tool tasks with verifiable rewards. Use a prepared environment and a model with a supported tool-calling template.",
    file: "train.grpo.jsonl",
  },
};
function trainingMethods() {
  return `<div class="method-grid">${Object.entries(trainingOptions)
    .map(
      ([method, item]) =>
        `<button class="method-card" data-action="new-plan" data-kind="training" data-method="${method}"><span class="method-kicker">${{ sft: "START HERE", sft_env: "TEACH TOOL USE", dpo: "PREFERENCE TUNING", reward: "RLHF · STAGE 1", grpo: "RLHF · STAGE 2", grpo_env: "WORKFLOW REWARDS" }[method]}</span><strong>${esc(item.short)}</strong><span>${esc(item.text)}</span><small>${esc({ sft_env: "SFT", grpo_env: "GRPO" }[method] || method.toUpperCase())} ${icon("arrow")}</small></button>`,
    )
    .join("")}</div>`;
}
function updateTrainingFields() {
  const form = $("#action-form");
  if (form.dataset.planKind !== "training") return;
  const method = form.elements.method?.value || form.dataset.trainingMethod;
  $("#training-explanation").textContent = trainingOptions[method].text;
  const dataset = form.elements.prepared_dataset;
  if (dataset) {
    const workflow = ["sft_env", "grpo_env"].includes(method);
    const environments = new Set(state.environments.items.map((e) => e.id));
    for (const option of dataset.options) {
      option.disabled =
        workflow && !!option.value && !environments.has(option.value);
      option.hidden = option.disabled;
    }
    dataset.options[0].textContent = workflow
      ? "Choose a workflow environment"
      : "Choose a prepared dataset";
    if (dataset.selectedOptions[0]?.disabled) {
      dataset.value = "";
      form.elements.dataset_path.value = "";
      form.elements.dataset_sha256.value = "";
    }
  }
  for (const [key, active] of Object.entries({
    reward_model_pvc: method === "grpo",
    reward_model_path: method === "grpo",
    reward_model_sha256: method === "grpo",
    num_generations: ["grpo", "grpo_env"].includes(method),
    max_completion_length: ["grpo", "grpo_env"].includes(method),
    kl_beta: ["grpo", "grpo_env"].includes(method),
    feedback_origin: method === "reward",
    feedback_ref: method === "reward",
  })) {
    const input = form.elements[key];
    input.disabled = !active;
    input.required = active;
    input.closest("label").hidden = !active;
  }
}
async function usePreparedDataset() {
  const form = $("#action-form"),
    id = form.elements.prepared_dataset?.value;
  if (!id) return;
  const kind = form.dataset.planKind;
  const method = form.elements.method?.value || "sft";
  const file =
    kind === "evaluation" ? "test.eval.jsonl" : trainingOptions[method].file;
  const artifactKind = state.environments.items.some((e) => e.id === id)
    ? "environments"
    : "datasets";
  const m = await api(`/v1/data/artifacts/${artifactKind}/${id}`);
  // A request for the previous selection must not overwrite a newer one.
  if (
    form.elements.prepared_dataset?.value !== id ||
    form.dataset.planKind !== kind ||
    (form.elements.method?.value || "sft") !== method
  )
    return;
  if (!m.files[file]) {
    form.elements.dataset_path.value = "";
    form.elements.dataset_sha256.value = "";
    throw new Error(
      `${file} is missing. ${["sft_env", "grpo_env"].includes(method) ? "Choose a workflow environment for this method." : method === "grpo" ? "Rebuild the dataset to export training-only prompts." : "Build with a rejected answer field to use preferences."}`,
    );
  }
  form.elements.dataset_path.value = `/datasets/${id}/${file}`;
  form.elements.dataset_sha256.value = m.files[file];
  if (form.elements.metric)
    form.elements.metric.value = m.metric || m.spec.metric;
}
async function suggestFields() {
  const form = $("#build-form");
  const ids = [...form.querySelectorAll('[name="snapshot_ids"]:checked')].map(
    (e) => e.value,
  );
  const key = ids.join(",");
  form.dataset.previewKey = key;
  $("#mapping-preview").innerHTML =
    '<p class="hint">Reading source fields…</p>';
  if (!ids.length) {
    $("#mapping-preview").textContent =
      "Select a source to preview its fields.";
    return;
  }
  const previews = await Promise.all(
    ids.map((id) => api(`/v1/data/snapshots/${id}/preview`)),
  );
  if (form.dataset.previewKey !== key) return;
  const shared = previews[0].fields.filter((f) =>
    previews.every((p) => p.fields.some((other) => other.path === f.path)),
  );
  $("#field-options").innerHTML = shared
    .map(
      (f) =>
        `<option value="${esc(f.path)}">${esc(f.types.join(", "))}</option>`,
    )
    .join("");
  for (const role of [
    "input_field",
    "target_field",
    "group_field",
    "rejected_field",
  ]) {
    const guess = previews[0].suggestions[role];
    form.elements[role].value =
      guess && previews.every((p) => p.suggestions[role] === guess)
        ? guess
        : "";
  }
  const metric = previews[0].suggestions.metric;
  if (metric && previews.every((p) => p.suggestions.metric === metric))
    form.elements.metric.value = metric;
  $("#mapping-preview").innerHTML =
    `<p class="hint">Suggested from up to 50 records per source. Review each field, especially the entity group.</p><details><summary>Preview first records</summary>${previewTable(previews[0])}</details>`;
}
function previewTable(preview) {
  const fields = preview.fields.slice(0, 8);
  return `<div class="table-wrap preview-table"><table><thead><tr>${fields.map((f) => `<th>${esc(f.path)}</th>`).join("")}</tr></thead><tbody>${preview.sample.map((row) => `<tr>${fields.map((f) => `<td>${esc(row[f.path])}</td>`).join("")}</tr>`).join("")}</tbody></table></div><p class="hint">Up to 5 records, 8 columns and 500 characters per cell shown. Full files remain available for download.</p>`;
}
function decisionPanel() {
  const cards = state.scorecards
    .map(
      (r) =>
        `<div class="file-row"><div><button class="row-button" data-action="scorecard" data-id="${r.id}">${esc(r.content.name)}</button><small>${esc(labelStatus(r.content.recommendation.action))}</small></div>${badge(r.content.transport === "fixture" ? "Simulated" : r.content.evidence_kind)}</div>`,
    )
    .join("");
  const policies = state.policies
    .map(
      (p) =>
        `<button class="text-button" data-action="policy" data-id="${p.id}">${esc(p.content.name)} · ${short(p.id)}</button>`,
    )
    .join("");
  return panel(
    "Quality & cost",
    `<div class="panel-body"><p>Compare cost per successful task, including training, idle compute and human review.</p>${cards || '<p class="hint">Set assumptions before testing, then open a report to create a scorecard.</p>'}<div class="button-row">${policies}</div></div>`,
    button("Set cost assumptions", "new-policy"),
  );
}
function newProfile() {
  const fields = [
    slugField("name", "Setup name"),
    { name: "storage_class", label: "Storage class", required: true },
  ];
  for (const [name, label] of [
    ["training_image", "Training image"],
    ["evaluation_image", "Evaluation image"],
    ["serving_image", "Serving image"],
  ])
    fields.push({
      name,
      label,
      placeholder: "private-registry/image@sha256:…",
      hint: "Use an image you built and pinned. Leave unused workload types empty.",
    });
  for (const [name, label, value] of [
    ["weights_gib", "Model volume size (GiB)", 100],
    ["dataset_gib", "Dataset volume size (GiB)", 10],
    ["output_gib", "Output volume size (GiB)", 100],
  ])
    fields.push({
      name,
      label,
      value,
      type: "number",
      min: 1,
      max: 16384,
      required: true,
      advanced: true,
    });
  openForm(
    "Add compute setup",
    `Saved for ${state.workspace.cluster_context || "the operator's explicit context"}. This stores configuration only. It creates no cloud resources.`,
    fields,
    "Save setup",
    async (v) => {
      await post("/v1/cluster/profiles", v);
      await refresh();
      navigate("deployment");
      notify("Compute setup saved.");
    },
  );
}
function preparePlan() {
  const plan = state.selected.record;
  const profiles = state.profiles.filter(
    (p) => p.content.context === plan.target_context,
  );
  if (!profiles.length) {
    notify("Add a compute setup for this plan's cluster context first.", true);
    return;
  }
  openForm(
    "Prepare private storage",
    "Download namespace, isolation and storage resources for review. Input volumes must be populated before submission.",
    [
      {
        name: "profile_id",
        label: "Compute setup",
        required: true,
        options: profiles.map((p) => ({ value: p.id, label: p.content.name })),
      },
    ],
    "Download preparation",
    async (v) => {
      const r = await api(
        `/v1/plans/${plan.id}/preparation?profile_id=${encodeURIComponent(v.profile_id)}`,
      );
      saveBlob(
        new Blob(
          [json({ apiVersion: "v1", kind: "List", items: r.resources })],
          { type: "application/json" },
        ),
        `${plan.id}-preparation.json`,
      );
      notify("Preparation downloaded. No cluster resources changed.");
    },
  );
}
function newPolicy(report = null) {
  const targets = report
    ? Object.entries(report.targets)
    : [
        ["frontier-api", {}],
        ["private-model", {}],
      ];
  const fields = [
    slugField("name", "Comparison name"),
    {
      name: "price_date",
      label: "Price date",
      type: "date",
      value: new Date().toISOString().slice(0, 10),
      required: true,
    },
    {
      name: "price_source",
      label: "Price source",
      placeholder: "Provider price page or your compute quote",
      required: true,
    },
    {
      name: "monthly_tasks",
      label: "Tasks per month",
      type: "number",
      value: 10000,
      min: 1,
      required: true,
    },
    {
      name: "min_score",
      label: "Minimum pass rate",
      type: "number",
      value: 0.9,
      min: 0,
      max: 1,
      step: 0.01,
      required: true,
    },
    {
      name: "min_samples",
      label: "Minimum test cases",
      type: "number",
      value: 30,
      min: 1,
      required: true,
    },
  ];
  for (let i = 0; i < targets.length; i++) {
    const prefix = `Model ${i + 1}`;
    fields.push(
      slugField(`m${i}.target`, `${prefix} · target name`, targets[i][0]),
      {
        name: `m${i}.model`,
        label: `${prefix} · model ID`,
        value: targets[i][1].model || "",
        required: true,
      },
      {
        name: `m${i}.model_revision`,
        label: `${prefix} · exact version`,
        value: targets[i][1].model_revision || "",
        required: true,
      },
      {
        name: `m${i}.category`,
        label: `${prefix} · type`,
        options: [
          { value: "frontier_api", label: "Frontier API" },
          { value: "open_base", label: "Open base model" },
          { value: "tuned_model", label: "Tuned model" },
        ],
        value: i ? "open_base" : "frontier_api",
        required: true,
      },
    );
    for (const [key, label] of [
      ["input_usd_per_million", "Input price / 1M tokens ($)"],
      ["output_usd_per_million", "Output price / 1M tokens ($)"],
    ])
      fields.push({
        name: `m${i}.${key}`,
        label: `${prefix} · ${label}`,
        type: "number",
        min: 0,
        step: "any",
        required: true,
        hint: "Enter 0 for dedicated compute, then add its costs below.",
      });
    for (const [key, label, value] of [
      ["retry_factor", "Attempts per task", 1],
      ["scoring_usd_per_attempt", "Scoring cost per attempt ($)", 0],
      ["gpu_hourly_usd", "GPU price per hour ($)", 0],
      ["gpu_count", "GPUs", 0],
      ["provisioned_hours_per_month", "Provisioned hours / month", 0],
      ["productive_hours_per_month", "Productive hours / month", 0],
      ["other_monthly_usd", "Other operations / month ($)", 0],
      ["training_usd", "Training cost ($)", 0],
      ["amortization_tasks", "Tasks sharing training cost", 10000],
      ["review_minutes_baseline", "Review minutes without lessons", 0],
      ["review_minutes_with_lessons", "Review minutes with lessons", 0],
      ["reviewer_hourly_usd", "Reviewer hourly rate ($)", 0],
    ])
      fields.push({
        name: `m${i}.${key}`,
        label: `${prefix} · ${label}`,
        type: "number",
        min: key === "amortization_tasks" || key === "retry_factor" ? 1 : 0,
        step: "any",
        value,
        advanced: true,
      });
  }
  fields.push(
    {
      name: "max_p95_ms",
      label: "p95 latency limit (ms)",
      type: "number",
      min: 1,
      advanced: true,
    },
    {
      name: "max_usd_per_success",
      label: "Cost limit per success ($)",
      type: "number",
      min: 0,
      step: "any",
      advanced: true,
    },
    confirmation(
      "I reviewed the cost inputs, including compute, retries and review time.",
    ),
  );
  openForm(
    "Set comparison assumptions",
    "Save quality thresholds and costs before the final test. Unknown prices must be filled in; zero means you explicitly expect no charge.",
    fields,
    "Save assumptions",
    async (v) => {
      const models = targets.map((_, i) =>
        Object.fromEntries(
          Object.entries(v)
            .filter(([k]) => k.startsWith(`m${i}.`))
            .map(([k, value]) => [k.slice(3), value]),
        ),
      );
      const body = Object.fromEntries(
        Object.entries(v).filter(
          ([k]) => !/^m\d+\./.test(k) && k !== "confirmed",
        ),
      );
      const p = await post("/v1/decisions/policies", {
        ...body,
        models,
        assumptions_reviewed: v.confirmed,
      });
      await refresh();
      if (report) {
        const card = await post("/v1/decisions/scorecards", {
          report_id: report.id,
          policy_id: p.id,
        });
        await refresh();
        await inspectScorecard(card.id);
        return;
      }
      inspectPolicy(p.id);
      notify(
        "Assumptions saved. Bind this policy when running the comparison.",
      );
    },
  );
}
function inspectPolicy(id) {
  const p = state.policies.find((p) => p.id === id);
  showDetail(
    p.content.name,
    "Saved cost assumptions",
    `<p>Use this policy before running the final comparison. Set <code>evaluation_split: test</code> in an independently held-out suite and match each model revision.</p><pre class="code">faraday learn compare LESSON_SET suite.yaml targets.json \\\n  --decision-policy ${esc(id)} --dry-run --max-requests 200\n\n# Review the preview before approving its digest.\nfaraday learn compare LESSON_SET suite.yaml targets.json \\\n  --decision-policy ${esc(id)} --max-requests 200 --approved-plan PLAN_DIGEST</pre><p class="hint">The dry run makes no provider requests. Only the approved command calls your configured model endpoints.</p>${rawDetails(p, "Policy and model costs")}`,
  );
}
function assessReport() {
  const report = state.selected.record;
  const policies = state.policies.filter(
    (p) =>
      p.content.models.length === Object.keys(report.targets).length &&
      p.content.models.every(
        (m) => report.targets[m.target]?.model === m.model,
      ),
  );
  if (!policies.length) {
    newPolicy(report);
    return;
  }
  openForm(
    "Compare quality & cost",
    "Uses the saved report. It does not call models or deploy anything. A policy added after testing produces an exploratory scorecard only.",
    [
      {
        name: "policy_id",
        label: "Cost assumptions",
        required: true,
        options: policies.map((p) => ({
          value: p.id,
          label: p.content.name,
        })),
      },
    ],
    "Create scorecard",
    async (v) => {
      const card = await post("/v1/decisions/scorecards", {
        ...v,
        report_id: report.id,
      });
      await refresh();
      await inspectScorecard(card.id);
    },
  );
}
async function inspectScorecard(id) {
  const r = await api(`/v1/decisions/scorecards/${id}`),
    c = r.content;
  showDetail(
    c.name,
    "Quality & cost",
    `<div class="method-note"><strong>${esc(labelStatus(c.recommendation.action))}</strong><p>${esc(c.recommendation.reasons.map(labelStatus).join(" · "))}</p></div><p>${c.monthly_tasks.toLocaleString()} tasks / month · Prices dated ${esc(c.price_date)}</p><div class="table-wrap"><table><thead><tr><th>Model</th><th>Pass rate</th><th>95% interval</th><th>p95</th><th>Cost / success</th><th>Criteria</th></tr></thead><tbody>${c.rows.map((row) => `<tr><td>${esc(row.target)}<small>${row.arm === "baseline" ? "Baseline" : "With lessons"}</small></td><td>${(row.score * 100).toFixed(1)}%</td><td>${row.confidence_interval_95.map((v) => (v * 100).toFixed(1)).join("–")}%</td><td>${row.latency_ms.p95} ms</td><td>${row.cost.usd_per_success === null ? "Unknown" : "$" + row.cost.usd_per_success.toFixed(4)}</td><td>${badge(row.criteria_passed ? "passed" : "blocked")}</td></tr>`).join("")}</tbody></table></div><p class="hint">Cost is an estimate using your inputs. No production setting changed.</p>${rawDetails(c, "Cost breakdowns, reasons and assumptions")}`,
  );
}
const planLabels = {
  reward_model_pvc: "Reward model volume",
  reward_model_path: "Reward model path",
  reward_model_sha256: "Reward manifest SHA-256",
  feedback_origin: "Preference origin",
  feedback_ref: "Preference review reference",
  num_generations: "Answers per prompt",
  max_completion_length: "Maximum answer tokens",
  kl_beta: "KL penalty",
  image: "Container image",
  name: "Plan name",
  target_namespace: "Target namespace",
  target_service: "Target service",
  served_model_name: "Served model name",
  dataset_pvc: "Dataset volume (PVC)",
  dataset_path: "Dataset path",
  dataset_sha256: "Dataset SHA-256",
  api_key_secret: "API key Secret",
  metric: "Scoring metric",
  min_score: "Minimum score",
  max_samples: "Maximum samples",
  max_tokens: "Maximum output tokens",
  request_timeout_seconds: "Request timeout (seconds)",
  timeout_seconds: "Job timeout (seconds)",
  cleanup_after_seconds: "Cleanup delay (seconds)",
  model_path: "Model path",
  model_pvc: "Model volume (PVC)",
  gpu_count: "GPU count",
  max_model_len: "Context length",
  tool_call_parser: "Native tool parser",
  method: "Training method",
  base_model_pvc: "Base model volume (PVC)",
  base_model_path: "Base model path",
  base_model_sha256: "Base model snapshot SHA-256",
  output_pvc: "Output volume (PVC)",
  max_steps: "Maximum training steps",
  max_length: "Sequence length",
  lora_rank: "LoRA rank",
  learning_rate: "Learning rate",
  batch_size: "Batch size",
  gradient_accumulation_steps: "Gradient accumulation steps",
  cpu_millis: "CPU (millicores)",
  memory_mib: "Memory (MiB)",
  ephemeral_storage_mib: "Ephemeral storage (MiB)",
};
function newPlan(kind, method = "sft", datasetId = "", learningDraft = null) {
  if (!requireConnection()) return;
  const epoch = state.epoch;
  const tenant = state.workspace.tenant;
  const schema =
    state.schemas[
      {
        model: "ModelSpec",
        training: "TrainingSpec",
        evaluation: "EvaluationSpec",
      }[kind]
    ];
  if (!schema)
    throw new Error("Refresh the workspace to load the plan schema.");
  const fields = [];
  if (kind === "training")
    fields.push(
      {
        name: "compute_budget.max_compute_usd",
        required: !!learningDraft,
        label: "Training compute budget ($)",
        type: "number",
        min: 0.01,
        step: "any",
        hint: "Required before submitting. Checked against the job deadline and GPU rate.",
      },
      {
        name: "compute_budget.gpu_hourly_usd",
        required: !!learningDraft,
        label: "GPU rate per hour ($)",
        type: "number",
        min: 0.01,
        step: "any",
        advanced: true,
      },
      {
        name: "compute_budget.price_ref",
        required: !!learningDraft,
        label: "GPU price source",
        advanced: true,
        hint: "Your quote or provider price reference. Storage and idle cluster costs are separate.",
      },
    );
  const prepared = [...art("datasets"), ...state.environments.items];
  if (kind !== "model" && prepared.length && !learningDraft)
    fields.push({
      name: "prepared_dataset",
      label: "Dataset",
      value: datasetId,
      options: [
        { value: "", label: "Choose a prepared dataset" },
        ...prepared.map((a) => ({
          value: a.id,
          label: `${a.name} · ${a.counts.train} training examples`,
        })),
      ],
      hint: "Fills the file path and verified hash. Your operator stages this version on the compute volume.",
    });
  if (plansOf(kind).length || state.profiles.length)
    fields.push({
      name: "compute_setup",
      label: "Compute setup",
      options: [
        { value: "", label: "Configure a new setup" },
        ...state.profiles
          .filter((p) => p.content.context === state.workspace.cluster_context)
          .map((p) => ({ value: `profile:${p.id}`, label: p.content.name })),
        ...plansOf(kind).map((p) => ({
          value: p.id,
          label: `Reuse ${p.spec.name}`,
        })),
      ],
      hint: "Saved compute setups fill infrastructure settings. Inspect advanced settings before submitting.",
    });
  if (kind === "evaluation" && plansOf("model").length)
    fields.push({
      name: "existing_model",
      label: "Use a serving plan",
      options: [
        { value: "", label: "Enter the target manually" },
        ...plansOf("model").map((p) => ({
          value: p.id,
          label: `${p.spec.name} · ${short(p.id)}`,
        })),
      ],
      hint: "Fills the target namespace, service and served model name.",
    });
  for (const [key, property] of Object.entries(schema.properties)) {
    if (["kind", "tenant", "resources", "compute_budget"].includes(key))
      continue;
    if (
      learningDraft &&
      [
        "name",
        "method",
        "dataset_path",
        "dataset_sha256",
        "max_steps",
      ].includes(key)
    )
      continue;
    const s = property.anyOf
      ? { ...property, ...property.anyOf.find((item) => item.type !== "null") }
      : property;
    fields.push({
      name: key,
      label: planLabels[key] || s.title,
      required: (schema.required || []).includes(key),
      type: s.type === "integer" || s.type === "number" ? "number" : "text",
      options:
        key === "method"
          ? Object.entries(trainingOptions).map(([value, item]) => ({
              value,
              label: item.title,
            }))
          : key === "feedback_origin"
            ? [
                { value: "", label: "Choose preference origin" },
                { value: "human", label: "Reviewed human preferences" },
                { value: "synthetic", label: "Synthetic preferences" },
              ]
            : key === "tool_call_parser"
              ? [
                  { value: "", label: "Text only" },
                  ...s.enum.map((value) => ({ value, label: value })),
                ]
              : s.enum,
      value: key === "method" ? method : (s.default ?? ""),
      pattern: s.pattern,
      min:
        s.minimum ??
        (s.exclusiveMinimum !== undefined
          ? s.exclusiveMinimum + 0.000001
          : undefined),
      max: s.maximum,
      step: s.type === "integer" ? 1 : "any",
      maxLength: s.maxLength,
      advanced: ![
        "name",
        "method",
        "min_score",
        "metric",
        "max_steps",
      ].includes(key),
      placeholder:
        key === "image"
          ? "registry/image@sha256:…"
          : key.endsWith("_path")
            ? key.includes("model")
              ? "/models/model"
              : kind === "evaluation"
                ? "/datasets/test.eval.jsonl"
                : "/datasets/train.sft.jsonl"
            : "",
      hint:
        key === "image"
          ? "Use a real image pinned by its SHA-256 digest."
          : key === "base_model_sha256"
            ? "Run faraday train inspect-model on your local model. Pin its hash to verify every file before training."
          : key === "dataset_sha256"
            ? "Hash of the exact dataset file mounted in the cluster."
            : key === "api_key_secret"
              ? "Name of an existing Kubernetes Secret. Do not enter the credential here."
              : key === "tool_call_parser"
                ? "Choose the parser supported by this model and template. Qwen2.5 uses hermes."
                : "",
    });
  }
  const resources = state.schemas.Resources;
  for (const [key, s] of Object.entries(resources.properties))
    fields.push({
      name: `resources.${key}`,
      label: planLabels[key],
      type: "number",
      value:
        schema.properties.resources.default?.[key] ??
        {
          cpu_millis: kind === "evaluation" ? 1000 : 4000,
          memory_mib:
            kind === "model" ? 16384 : kind === "training" ? 32768 : 1024,
          ephemeral_storage_mib: kind === "training" ? 8192 : 1024,
        }[key],
      required: true,
      min: s.minimum,
      max: s.maximum,
      step: 1,
      advanced: true,
    });
  openForm(
    learningDraft
      ? "Connect compute"
      : kind === "training"
        ? "New training plan"
        : kind === "model"
          ? "New serving plan"
          : "New evaluation",
    learningDraft
      ? `Create an unapproved job plan for ${learningDraft.spec.name}, revision ${learningDraft.revision}. Verify the model, staged data and compute settings. Nothing starts here.`
      : `Create a draft for tenant ${state.workspace.tenant}. This does not submit a workload.`,
    fields,
    learningDraft ? "Create job plan" : "Create plan",
    async (v) => {
      if (epoch !== state.epoch)
        throw new Error("Reconnect before creating this plan.");
      const body = { kind, tenant, resources: {} };
      for (const [key, value] of Object.entries(v)) {
        if (
          ["existing_model", "prepared_dataset", "compute_setup"].includes(key)
        )
          continue;
        if (key.startsWith("compute_budget.")) {
          body.compute_budget ||= {};
          body.compute_budget[key.split(".")[1]] = value;
        } else if (key.startsWith("resources."))
          body.resources[key.split(".")[1]] = value;
        else body[key] = value;
      }
      let p;
      if (learningDraft) {
        delete body.kind;
        delete body.tenant;
        p = await post(`/v1/training-drafts/${learningDraft.id}/plan`, {
          expected_digest: learningDraft.digest,
          setup: body,
        });
      } else p = await post("/v1/plans", body);
      if (epoch !== state.epoch) return;
      await refresh();
      if (epoch !== state.epoch) return;
      navigate(
        kind === "model"
          ? "models"
          : kind === "evaluation"
            ? "evals"
            : "training",
      );
      await inspectPlan(p.id);
      notify("Draft plan created. Review it before approval.");
    },
    {
      extra:
        kind === "training"
          ? `<div id="training-explanation" class="method-note" aria-live="polite"></div>${learningDraft ? `<p><strong>${esc(learningDraft.spec.model_choice)}</strong> · ${esc(learningDraft.source.name)} · ${learningDraft.source.counts.train} training examples</p><p class="hint">Bound training file: ${esc(learningDraft.source.file)}. The data version and learning choices cannot change in this form. Model identity and cluster inputs still need verification.</p>` : ""}`
          : "",
    },
  );
  $("#action-form").dataset.planKind = kind;
  $("#action-form").dataset.trainingMethod = method;
  const settings = $("#action-fields details");
  if (settings)
    settings.querySelector("summary").textContent =
      "Compute setup & advanced settings";
  updateTrainingFields();
  if (datasetId && !learningDraft)
    usePreparedDataset().catch((e) => notify(e.message, true));
}
async function openBuild(selectedId = "") {
  if (!requireConnection()) return;
  const sources = art("snapshots").filter((a) =>
    ["erp_jsonl", "erp_csv"].includes(a.source_kind),
  );
  if (!sources.length) {
    notify("Import an ERP source or load the sample first.");
    return;
  }
  $("#snapshot-options").innerHTML = sources
    .map(
      (a, i) =>
        `<label class="check-label"><input type="checkbox" name="snapshot_ids" value="${a.id}" ${(selectedId ? selectedId === a.id : i === 0) ? "checked" : ""} />${esc(a.name)} · ${short(a.id)} · ${esc(a.evidence_kind)}</label>`,
    )
    .join("");
  $("#build-form .form-error").textContent = "";
  $("#build-dialog").showModal();
  await suggestFields();
}
function newCorrection() {
  openForm(
    "Record correction",
    "Record the changed answer, the reason and where the lesson applies.",
    [
      slugField("workflow", "Workflow"),
      slugField("lesson_key", "Lesson key"),
      scopeField,
      ...[
        ["input", "Input"],
        ["original_output", "Original answer"],
        ["corrected_output", "Corrected answer"],
        ["lesson", "Lesson"],
        ["reason", "Reason"],
      ].map(([name, label]) => ({
        name,
        label,
        type: "textarea",
        required: true,
        rows: 3,
        maxLength: 32000,
      })),
      {
        name: "source_ref",
        label: "Source reference",
        required: true,
        maxLength: 1000,
      },
      {
        name: "submitted_by",
        label: "Submitted by",
        required: true,
        maxLength: 160,
      },
    ],
    "Record correction",
    async (v) => {
      const c = await post("/v1/learning/corrections", v);
      await refresh();
      navigate("reviews");
      await inspectCorrection(c.id);
      notify("Correction recorded. Review is pending.");
    },
  );
}
function buildCapability() {
  const approved = state.corrections.filter((c) => c.status === "approved");
  if (!approved.length) {
    notify("Approve at least one correction before building a lesson set.");
    return;
  }
  openForm(
    "Build lesson set",
    "Select approved corrections from one workflow. Building creates a draft version.",
    [
      slugField("name", "Lesson set name"),
      {
        name: "workflow",
        label: "Workflow",
        required: true,
        options: [...new Set(approved.map((c) => c.content.workflow))],
      },
      {
        name: "correction_ids",
        label: "Approved corrections",
        type: "choices",
        options: approved.map((c) => ({
          value: c.id,
          label: `${c.content.lesson_key} · ${c.content.workflow} · ${short(c.id)}`,
        })),
      },
    ],
    "Build version",
    async (v) => {
      if (!v.correction_ids.length)
        throw new Error("Select at least one approved correction.");
      const c = await post("/v1/learning/capabilities", v);
      await refresh();
      state.reviewTab = "capabilities";
      navigate("reviews");
      await inspectCapability(c.id);
      notify("Draft lesson set created.");
    },
  );
}
function reviewCorrection(decision) {
  const c = state.selected.record;
  openForm(
    decision === "approve" ? "Approve correction" : "Reject correction",
    `Reviewing ${c.content.lesson_key}. The decision applies to the displayed content digest.`,
    [
      {
        name: "digest",
        label: "Correction digest",
        value: c.digest,
        readonly: true,
        required: true,
      },
      reviewerField,
      { name: "note", label: "Review note", type: "textarea", maxLength: 2000 },
      confirmation(
        decision === "approve"
          ? "I reviewed the input, changed answer, lesson and scope."
          : "I reviewed this correction and want to reject it.",
      ),
    ],
    decision === "approve" ? "Approve correction" : "Reject correction",
    async ({ confirmed, ...v }) => {
      await post(`/v1/learning/corrections/${c.id}/review`, { ...v, decision });
      await refresh();
      await inspectCorrection(c.id);
      notify(`Correction ${decision === "approve" ? "approved" : "rejected"}.`);
    },
    { danger: decision === "reject" },
  );
}
function approvePlan() {
  const p = state.selected.record;
  openForm(
    "Approve plan",
    `${p.spec.name} · ${p.namespace} · context: ${p.target_context || "not configured"}`,
    [
      {
        name: "digest",
        label: "Plan digest",
        value: p.digest,
        readonly: true,
        required: true,
      },
      confirmation(
        "I reviewed this plan's configuration, manifest and cluster target.",
      ),
    ],
    "Approve plan",
    async (v) => {
      await post(`/v1/plans/${p.id}/approve`, { digest: v.digest });
      await refresh();
      await inspectPlan(p.id);
      notify("Plan approved. No workload was submitted.");
    },
  );
}
function mutatePlan(remove = false) {
  const p = state.selected.record;
  if (!state.workspace.apply_enabled)
    throw new Error("Cluster writes are disabled on this instance.");
  const expected = remove ? p.namespace : p.spec.name;
  openForm(
    remove ? "Delete namespace" : "Submit to cluster",
    remove
      ? `This deletes namespace ${p.namespace}, including its PVCs and Secrets, in ${p.target_context}. Storage may be lost.`
      : `Submit ${p.spec.name} to ${p.target_context}, namespace ${p.namespace}. This can start a paid workload.`,
    [
      { name: "target", label: `Type ${expected} to confirm`, required: true },
      confirmation(
        remove
          ? "I reviewed the namespace and storage to be deleted."
          : "I approve starting this workload on the displayed cluster.",
      ),
    ],
    remove ? "Delete namespace" : "Submit workload",
    async (v) => {
      if (v.target !== expected)
        throw new Error(
          "The confirmation does not match the displayed target.",
        );
      if (remove) await api(`/v1/plans/${p.id}`, { method: "DELETE" });
      else await post(`/v1/plans/${p.id}/apply`);
      await refresh();
      await inspectPlan(p.id);
      notify(
        remove
          ? "Deletion requested. Check live status to confirm completion."
          : "Workload submitted. Check live status for readiness.",
      );
    },
    { danger: remove },
  );
}
function releaseCheck() {
  const models = plansOf("model"),
    evals = plansOf("evaluation");
  if (!models.length || !evals.length) {
    notify(
      "Create a serving plan and its evaluation before checking release eligibility.",
    );
    return;
  }
  const opts = (items) =>
    items.map((p) => ({
      value: p.id,
      label: `${p.spec.name} · ${short(p.id)}`,
    }));
  openForm(
    "Check release eligibility",
    "Collects evaluation results and reads live model readiness. Does not change production traffic.",
    [
      {
        name: "model_id",
        label: "Model plan",
        required: true,
        options: opts(models),
      },
      {
        name: "evaluation_id",
        label: "Evaluation plan",
        required: true,
        options: opts(evals),
      },
      {
        name: "baseline_id",
        label: "Baseline evaluation",
        options: [{ value: "", label: "No baseline" }, ...opts(evals)],
      },
    ],
    "Check eligibility",
    async (v) => {
      const r = await api(`/v1/release-check?${new URLSearchParams(v)}`);
      showDetail(
        "Release check",
        "Readiness and evaluation",
        `${badge(r.eligible ? "passed" : "blocked")}${kv([
          ["Score", esc(r.score)],
          ["Production changed", r.production_changed ? "Yes" : "No"],
        ])}${r.reasons.length ? `<ul class="muted">${r.reasons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul>` : '<p class="muted">The configured eligibility checks passed.</p>'}${rawDetails(r)}`,
      );
    },
  );
}
function activateCapability() {
  const c = state.selected.record;
  const eligible = state.reports.filter(
    (r) => r.capability_id === c.id && r.activation_eligible,
  );
  if (!eligible.length) {
    notify(
      "No eligible report. Run a passing HTTP comparison on customer-labeled cases first.",
      true,
    );
    return;
  }
  openForm(
    "Activate lesson set",
    `Activate ${c.content.name} v${c.content.version}. This replaces the active version of this lesson set.`,
    [
      {
        name: "digest",
        label: "Version digest",
        value: c.digest,
        readonly: true,
        required: true,
      },
      {
        name: "report_id",
        label: "Passing comparison report",
        required: true,
        options: eligible.map((r) => ({
          value: r.id,
          label: `${short(r.id)} · ${date(r.created_at)}`,
        })),
      },
      reviewerField,
      confirmation(
        "I reviewed this version and its customer evaluation evidence.",
      ),
    ],
    "Activate version",
    async ({ confirmed, ...v }) => {
      await post(`/v1/learning/capabilities/${c.id}/activate`, v);
      await refresh();
      await inspectCapability(c.id);
      notify("Lesson set activated.");
    },
  );
}
function deactivateCapability() {
  const c = state.selected.record;
  openForm(
    "Withdraw lesson set",
    `Stop returning guidance from ${c.content.name} v${c.content.version}. History is retained.`,
    [
      reviewerField,
      { name: "reason", label: "Reason", type: "textarea", required: true },
      confirmation("I want to withdraw this active version."),
    ],
    "Withdraw version",
    async ({ confirmed, ...v }) => {
      await post(`/v1/learning/capabilities/${c.id}/deactivate`, {
        ...v,
        digest: c.digest,
      });
      await refresh();
      await inspectCapability(c.id);
      notify("Lesson set withdrawn.");
    },
    { danger: true },
  );
}
function previewCapability(active = false) {
  const c = state.selected.record;
  openForm(
    active ? "Resolve active context" : "Preview scoped lessons",
    active
      ? "Returns matching lessons from the current active version."
      : "Inspect this version without activating it.",
    [scopeField],
    active ? "Resolve context" : "Preview lessons",
    async (v) => {
      const body = { name: c.content.name, workflow: c.content.workflow, ...v };
      const r = await post(
        active
          ? "/v1/learning/context"
          : `/v1/learning/capabilities/${c.id}/preview`,
        body,
      );
      $("#learning-output").innerHTML =
        `<h3>${r.lessons.length} matching lessons</h3><pre class="code">${esc(json(r))}</pre>`;
    },
  );
}
function compareHelp(id) {
  const c =
    id ||
    (state.selected?.type === "capability"
      ? state.selected.id
      : "CAPABILITY_ID");
  showDetail(
    "Compare model endpoints",
    "CLI workflow",
    `<p class="muted">Choose the models, then preview a comparison against your independent test set. Each model is tested with and without the reviewed lessons.</p>${button("Set up model providers", "provider-setup", "", "primary")}<pre class="code">${esc(snippets.compare.replaceAll("CAPABILITY_ID", c))}</pre><p class="muted">The preview makes no model requests. It shows destinations, credential checks and the request count. Execution stays in the CLI, with an explicit approval of that preview. Refresh Evaluations after the command finishes to review the saved report.</p><a class="text-button" href="https://github.com/Faraday-Cage-AI/faraday-compute/blob/main/docs/provider-comparisons.md" target="_blank" rel="noreferrer">Provider setup guide ↗</a>`,
  );
}
function loadPanel() {
  return panel(
    "Load tests",
    state.loadTests.length
      ? `<div class="table-wrap"><table><thead><tr><th>Run</th><th>State</th><th>Models / concurrency</th><th>Recorded / planned</th><th></th></tr></thead><tbody>${state.loadTests.map((r) => `<tr><td><button class="row-button mono" data-action="load-report" data-id="${esc(r.id)}">${short(r.id)}</button><small>${date(r.created_at)} · ${esc(r.transport === "fixture" ? "Simulated" : r.evidence_kind)}</small></td><td>${badge(r.status)}</td><td>${r.targets} / ${r.concurrency}</td><td>${r.settled} / ${r.planned}</td><td>${button("View results", "load-report", `data-id="${esc(r.id)}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`
      : empty(
          "No load tests yet",
          "Measure endpoint latency and throughput with a bounded number of concurrent requests. Start with a preview.",
          button("Set up a load test", "load-help"),
          "evals",
        ),
    button("Load test command", "load-help"),
    state.loadTests.length,
  );
}
function loadHelp() {
  showDetail(
    "Run a load test",
    "CLI workflow",
    `<p class="muted">Choose your model providers and use the same independent suite and lesson set as your quality comparison.</p>${button("Set up model providers", "provider-setup")}<pre class="code">${esc(snippets.benchmark)}</pre><p class="muted">The preview sends no provider requests. Defaults include one warmup request per model/arm, an error limit of five, and a five-minute deadline for starting new requests. Every setting is included in the approved preview.</p><p class="inline-note">Running calls may finish after cancellation. These limits are not a dollar spending cap. Results measure endpoint requests, not the full ERP or code workflow, and cannot approve a model release.</p>`,
  );
}
async function inspectLoadTest(id) {
  const r = await api(`/v1/learning/load-tests/${id}`);
  state.selected = { type: "load-test", id, record: r };
  const number = (value) =>
    value == null ? "Unknown" : Number(value).toFixed(1);
  const table = (batches) =>
    batches.length
      ? `<div class="table-wrap"><table><thead><tr><th>Model / arm</th><th>Round</th><th>Requests</th><th>Passed / errors</th><th>p95 ms</th><th>Completed / sec</th></tr></thead><tbody>${batches.map((b) => `<tr><td>${esc(b.target)}<small>${esc(labelStatus(b.arm))}</small></td><td>${b.repetition}</td><td>${b.summary.completed} / ${b.case_ids.length}${b.complete ? "" : " · partial"}</td><td>${b.summary.passed} / ${b.summary.errors}</td><td>${number(b.summary.latency_ms.p95)}</td><td>${number(b.completed_per_second)}</td></tr>`).join("")}</tbody></table></div>`
      : '<p class="muted">No finalized batches yet. The request journal below includes recorded partial work.</p>';
  showDetail(
    "Load test results",
    short(id),
    `${badge(r.status)} ${badge(r.transport === "fixture" ? "Simulated" : r.plan.evidence_kind)}${kv(
      [
        ["Concurrency", esc(r.plan.load.concurrency)],
        ["Repetitions", esc(r.plan.load.repetitions)],
        ["Planned requests", esc(r.plan.requests_planned)],
        ["Completed attempts", esc(r.summary.completed)],
        ["Unfinished outcomes", esc(r.summary.pending)],
        ["Distinct measured cases", esc(r.measured.unique_cases)],
        [
          "Reported tokens, including warmup",
          r.summary.usage_complete
            ? `${r.summary.reported_tokens.prompt} input / ${r.summary.reported_tokens.completion} output`
            : "Incomplete / unknown total",
        ],
      ],
    )}${r.status === "incomplete" ? '<p class="method-note">This run has not been finalized. Check the CLI or refresh to see new results. Unfinished requests may still have incurred charges.</p>' : ""}<h3>Measured batches</h3>${table(r.batches.filter((b) => b.phase === "measured"))}<details><summary>Warmup batches</summary>${table(r.batches.filter((b) => b.phase === "warmup"))}</details><p class="inline-note">Latency covers the client request and grading. Throughput includes scheduling and local journaling overhead; it is not a production capacity claim. Repeated cases are not independent quality samples. Use a separate quality comparison before release.</p><div class="button-row">${button("Refresh results", "load-report", `data-id="${esc(id)}"`)}${button("Download results", "download-report")}</div>${rawDetails(r, "Request journal and reviewed plan")}`,
  );
}
async function providerSetup() {
  const catalog = await api("/v1/providers");
  // Editing leaves the old preview behind; only a new validated configuration can be downloaded.
  $("#detail-dialog").close();
  state.providerConfiguration = null;
  const count = {
    name: "target_count",
    label: "Models to compare",
    type: "number",
    value: 2,
    options: [2, 3, 4, 5].map((n) => ({ value: n, label: `${n} models` })),
    required: true,
  };
  const groups = Array.from({ length: 5 }, (_, i) => [
    {
      name: `provider_${i}`,
      label: "Provider",
      value: i === 0 ? "together" : "custom",
      required: true,
      options: catalog.providers.map((p) => ({ value: p.id, label: p.name })),
    },
    slugField(
      `name_${i}`,
      "Report name",
      i === 0 ? "reference" : `candidate-${i}`,
    ),
    {
      name: `model_${i}`,
      label: "Model ID",
      required: true,
      maxLength: 200,
      hint: "Use the exact model ID accepted by this endpoint.",
    },
    {
      name: `model_revision_${i}`,
      label: "Model revision",
      required: true,
      maxLength: 200,
      hint: "Record the version or deployment revision. A model alias does not pin a version.",
    },
    {
      name: `region_${i}`,
      label: "AWS region",
      required: true,
      placeholder: "us-east-1",
      maxLength: 40,
    },
    {
      name: `base_url_${i}`,
      label: "Base URL",
      type: "url",
      required: true,
      placeholder: "https://model.example.com/v1",
      maxLength: 2000,
    },
    {
      name: `api_key_env_${i}`,
      label: "Credential variable name",
      required: true,
      value: "PRIVATE_MODEL_API_KEY",
      pattern: "[A-Z][A-Z0-9_]{0,100}",
      hint: "An environment-variable name, never the API key itself.",
    },
    {
      name: `completion_limit_parameter_${i}`,
      label: "Token limit parameter",
      value: "",
      options: [
        { value: "", label: "Provider default" },
        "max_tokens",
        "max_completion_tokens",
      ],
    },
    {
      name: `sampling_${i}`,
      label: "Sampling",
      required: true,
      value: "zero",
      options: [
        { value: "zero", label: "Temperature 0" },
        { value: "default", label: "Omit temperature (provider default)" },
      ],
    },
  ]);
  const limits = [
    {
      name: "max_tokens",
      label: "Max output tokens per request",
      type: "number",
      value: 512,
      min: 1,
      max: 8192,
      required: true,
    },
    {
      name: "timeout_seconds",
      label: "Timeout per request (seconds)",
      type: "number",
      value: 30,
      min: 1,
      max: 120,
      required: true,
    },
    {
      name: "min_score",
      label: "Minimum passing score",
      type: "number",
      value: 0.9,
      min: 0,
      max: 1,
      step: 0.01,
      required: true,
    },
    {
      name: "max_regression",
      label: "Allowed score drop against reference",
      type: "number",
      value: 0,
      min: 0,
      max: 1,
      step: 0.01,
      required: true,
    },
  ];
  const fields = [count, ...groups.flat(), ...limits];
  for (const f of fields)
    if (Object.hasOwn(state.providerDraft || {}, f.name))
      f.value = state.providerDraft[f.name];
  openForm(
    "Set up model providers",
    "The first model is your reference. Choices stay in this tab until you reload or disconnect. Setup makes no provider requests.",
    fields,
    "Review configuration",
    async (v) => {
      const targets = Array.from({ length: v.target_count }, (_, i) => {
        const target = {};
        for (const key of [
          "name",
          "provider",
          "model",
          "model_revision",
          "region",
          "base_url",
          "api_key_env",
          "completion_limit_parameter",
        ])
          if (v[`${key}_${i}`] !== undefined) target[key] = v[`${key}_${i}`];
        target.temperature = v[`sampling_${i}`] === "zero" ? 0 : null;
        return target;
      });
      const configuration = await post("/v1/providers/configuration", {
        source_target: targets[0].name,
        targets,
        ...Object.fromEntries(limits.map((f) => [f.name, v[f.name]])),
      });
      state.providerConfiguration = configuration;
      showDetail(
        "Your comparison configuration",
        "Ready to download",
        `<p class="muted">Save this file next to your test suite. Set the credential variables on the machine that will run the comparison.</p>${configuration.targets.map((t) => `<div class="file-row provider-target"><div><strong>${esc(t.name)}${t.name === configuration.source_target ? " · Reference" : ""}</strong><small>${esc(t.model)} · ${esc(t.model_revision)}</small><p class="mono">${esc(t.base_url)}/chat/completions</p><small>Credential variable: <code>${esc(t.api_key_env)}</code></small></div></div>`).join("")}<div class="button-row">${button("Download targets.json", "download-provider-config", "", "primary")}${button("Edit choices", "provider-setup")}</div><p class="inline-note">No provider credentials were read and no models were called. Confirm model availability, pricing and data permissions before running. Token and request limits are not a dollar spending cap.</p><pre class="code">${esc(snippets.compare)}</pre>${rawDetails(configuration, "Configuration JSON")}`,
      );
    },
  );
  const form = $("#action-form");
  form.dataset.providerSetup = "true";
  $("#action-fields").innerHTML =
    field(count) +
    groups
      .map(
        (fields, i) =>
          `<fieldset data-provider-index="${i}"><legend>${i === 0 ? "Reference model" : `Candidate ${i}`}</legend><div class="form-grid">${fields.slice(0, 7).map(field).join("")}</div><p class="hint" data-provider-note></p><details><summary>Request options</summary><div class="form-grid">${fields.slice(7).map(field).join("")}</div></details></fieldset>`,
      )
      .join("") +
    `<details><summary>Comparison limits & quality checks</summary><div class="form-grid">${limits.map(field).join("")}</div></details>`;
  form.providerCatalog = catalog.providers;
  updateProviderFields();
  form.elements.target_count.focus();
}
function rememberProviderDraft() {
  const form = $("#action-form");
  if (form.dataset.providerSetup !== "true") return;
  // Include disabled fields so switching providers or reducing model count doesn't erase work.
  // Submission still uses parseFields, which excludes disabled inputs.
  state.providerDraft = Object.fromEntries(
    [...form.querySelectorAll("input[name],select[name]")].map((input) => [
      input.name,
      input.value,
    ]),
  );
}
function updateProviderFields() {
  const form = $("#action-form");
  if (form.dataset.providerSetup !== "true") return;
  const count = Number(form.elements.target_count.value);
  form.querySelectorAll("[data-provider-index]").forEach((group) => {
    const i = Number(group.dataset.providerIndex),
      active = i < count;
    const provider = form.elements[`provider_${i}`].value;
    group.hidden = !active;
    group.querySelectorAll("input,select").forEach((input) => {
      const visible =
        input.name === `region_${i}`
          ? provider === "bedrock"
          : [`base_url_${i}`, `api_key_env_${i}`].includes(input.name)
            ? provider === "custom"
            : true;
      input.disabled = !active || !visible;
      input.closest("label").hidden = !visible;
    });
    const preset = form.providerCatalog.find((p) => p.id === provider);
    if (group.dataset.lastProvider && group.dataset.lastProvider !== provider)
      form.elements[`sampling_${i}`].value = preset.workflow_protocol === "json_actions" ? "default" : "zero";
    group.dataset.lastProvider = provider;
    group.querySelector("[data-provider-note]").textContent =
      preset.note +
      (provider !== "custom"
        ? ` Credential variable: ${preset.api_key_env}.`
        : "");
  });
}
function saveBlob(blob, filename) {
  const url = URL.createObjectURL(blob),
    a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  notify(`Export prepared: ${filename}`);
}
function showSearch() {
  if (!requireConnection()) return;
  $("#search-input").value = "";
  renderSearch();
  $("#search-dialog").showModal();
  $("#search-input").focus();
}
function renderSearch() {
  const q = $("#search-input").value.toLowerCase();
  const items = [
    ...Object.entries(names).map(([id, name]) => ({
      name,
      type: "Page",
      id,
      action: "page",
    })),
    ...state.plans.map((p) => ({
      name: p.spec.name,
      type: `${p.spec.kind} plan`,
      id: p.id,
      action: "plan",
    })),
    ...(state.workspace?.artifacts || []).map((a) => ({
      name: a.name,
      type: a.kind,
      id: a.id,
      kind: a.kind,
      action: "artifact",
    })),
    ...state.corrections.map((c) => ({
      name: c.content.lesson_key,
      type: "Correction",
      id: c.id,
      action: "correction",
    })),
    ...state.capabilities.map((c) => ({
      name: `${c.content.name} v${c.content.version}`,
      type: "Lesson set",
      id: c.id,
      action: "capability",
    })),
  ]
    .filter((x) => `${x.name} ${x.id}`.toLowerCase().includes(q))
    .slice(0, 12);
  $("#search-results").innerHTML = items.length
    ? items
        .map(
          (i) =>
            `<button class="search-result" data-search-result data-action="${i.action}" data-id="${esc(i.id)}" data-kind="${esc(i.kind || "")}"><span>${esc(i.name)}</span><small>${esc(i.type)}</small></button>`,
        )
        .join("")
    : '<p class="search-empty">No matching records.</p>';
}
document.addEventListener("click", async (event) => {
  const b = event.target.closest("button,a[data-page]");
  if (!b) return;
  if (b.hasAttribute("data-close")) {
    if (b.closest("form")?.dataset.busy !== "true") b.closest("dialog").close();
    return;
  }
  if (b.dataset.page) {
    navigate(b.dataset.page);
    return;
  }
  if (b.dataset.dataTab) {
    state.dataTab = b.dataset.dataTab;
    state.filter = "";
    render();
    return;
  }
  if (b.dataset.reviewTab) {
    state.reviewTab = b.dataset.reviewTab;
    state.filter = "";
    render();
    return;
  }
  const action = b.dataset.action;
  if (!action) return;
  if (b.hasAttribute("data-search-result")) $("#search-dialog").close();
  try {
    if (action.startsWith("console-")) {
      if (state.workspace) consoleListAction(action, b);
      return;
    }
    if (action.startsWith("api-example-")) {
      await apiExampleAction(action, b);
      return;
    }
    if (action.startsWith("trace-")) {
      await traceAction(action, b);
      return;
    }
    if (action === "connect") {
      requireConnection();
      return;
    }
    if (action === "connection-retry") {
      await connectCompanySession();
      return;
    }
    if (action === "connection-reload") {
      location.reload();
      return;
    }
    if (action === "page") {
      navigate(b.dataset.id);
      return;
    }
    if (action === "copy") {
      await navigator.clipboard.writeText(snippets[b.dataset.key]);
      notify("Command copied.");
      return;
    }
    if (action === "inference-sample") {
      showInferenceSample();
      return;
    }
    if (!requireConnection()) return;
    b.disabled = true;
    if (action.startsWith("inference-")) await inferenceAction(action, b);
    if (action.startsWith("env-")) await environmentAction(action, b);
    if (action.startsWith("training-draft-"))
      return await trainingDraftAction(action, b);
    if (action.startsWith("owned-"))
      return await modelInventoryAction(action, b);
    if (action.startsWith("recorded-"))
      return await recordedTrainingAction(action, b);
    if (action.startsWith("managed-"))
      return await managedRunAction(action, b);
    if (action === "import") {
      $("#import-form .form-error").textContent = "";
      $("#import-dialog").showModal();
    }
    if (action === "build") await openBuild(b.dataset.id || "");
    if (action === "new-policy") newPolicy();
    if (action === "policy") inspectPolicy(b.dataset.id);
    if (action === "assess") assessReport();
    if (action === "scorecard") await inspectScorecard(b.dataset.id);
    if (action === "new-profile") newProfile();
    if (action === "prepare-plan") preparePlan();
    if (action === "training-inputs") await showTrainingInputs();
    if (action === "download-training-inputs") {
      const id = state.selected.id, epoch = state.epoch;
      const blob = await api(`/v1/plans/${id}/training-inputs/download`, { blob: true });
      if (state.epoch === epoch && state.selected?.id === id)
        saveBlob(blob, `${id}-inputs.zip`);
    }
    if (action === "cluster-check") {
      const r = await api("/v1/cluster/check");
      if ($("#cluster-output"))
        $("#cluster-output").innerHTML =
          r.checks
            .map(
              (c) =>
                `<div class="file-row"><div><strong>${esc(labelStatus(c.name))}</strong><small>${esc(c.detail)}</small></div>${badge(c.status)}</div>`,
            )
            .join("") + rawDetails(r, "Inventory and remaining checks");
    }
    if (action === "demo") {
      await post("/v1/data/demo");
      await refresh();
      state.dataTab = "datasets";
      navigate("data");
      notify("Sample source and dataset created. Both are labeled synthetic.");
    }
    if (action === "artifact")
      await inspectArtifact(b.dataset.kind, b.dataset.id);
    if (action === "verify-artifact") {
      await api(
        `/v1/data/artifacts/${state.selected.kind}/${state.selected.id}`,
      );
      notify("Manifest and file hashes verified.");
    }
    if (action === "download") {
      const { kind, id } = state.selected;
      const filename = b.dataset.file;
      saveBlob(
        await api(
          `/v1/data/artifacts/${kind}/${id}/files/${encodeURIComponent(filename)}`,
          { blob: true },
        ),
        filename,
      );
    }
    if (action === "plan") await inspectPlan(b.dataset.id);
    if (action === "new-plan" && b.dataset.kind === "training")
      learningDraftForm(b.dataset.method || "sft", b.dataset.dataset || "");
    else if (action === "new-plan" || action === "new-job-plan")
      newPlan(
        b.dataset.kind || "model",
        b.dataset.method || "sft",
        b.dataset.dataset || "",
      );
    if (action === "approve-plan") approvePlan();
    if (action === "apply-plan") mutatePlan();
    if (action === "delete-plan") mutatePlan(true);
    if (["observe-plan", "results-plan", "events-plan"].includes(action)) {
      const endpoint = {
        "observe-plan": "status",
        "results-plan": "results",
        "events-plan": "events",
      }[action];
      const r = await api(`/v1/plans/${state.selected.id}/${endpoint}`);
      $("#plan-output").innerHTML =
        action === "events-plan"
          ? `<h3>Audit trail</h3>${eventsHTML(r)}`
          : action === "observe-plan"
            ? `<h3>Live status</h3><p>${badge(r.phase)}</p><p class="inline-note">Observed ${esc(timestamp(r.observed_at))}. Saved plan state: ${esc(r.plan_status)}.</p>${rawDetails(r, "Status details")}`
            : `<h3>Evaluation results</h3><p>${badge(r.gate_passed ? "passed" : "blocked")}</p>${kv(
                [
                  ["Score", `${(r.score * 100).toFixed(1)}%`],
                  ["Cases", esc(r.total)],
                  ["Errors", esc(r.errors)],
                ],
              )}${rawDetails(r, "Complete results")}`;
    }
    if (["yaml-plan", "foundation-plan"].includes(action))
      saveBlob(
        await api(
          `/v1/plans/${state.selected.id}/manifests?foundation_only=${action === "foundation-plan"}`,
          { blob: true },
        ),
        `${state.selected.record.spec.name}${action === "foundation-plan" ? "-foundation" : ""}.yaml`,
      );
    if (action === "release-check") releaseCheck();
    if (action === "new-correction") newCorrection();
    if (action === "correction") await inspectCorrection(b.dataset.id);
    if (action === "review-correction") reviewCorrection(b.dataset.decision);
    if (action === "build-capability") buildCapability();
    if (action === "capability") await inspectCapability(b.dataset.id);
    if (action === "export-capability")
      saveBlob(
        await api(`/v1/learning/capabilities/${state.selected.id}/export`, {
          blob: true,
        }),
        `${state.selected.record.content.name}-v${state.selected.record.content.version}.zip`,
      );
    if (action === "preview-capability") previewCapability();
    if (action === "active-context") previewCapability(true);
    if (action === "activate-capability") activateCapability();
    if (action === "deactivate-capability") deactivateCapability();
    if (action === "events-learning") {
      const r = await api(`/v1/learning/events/${state.selected.id}`);
      $("#learning-output").innerHTML = `<h3>Audit trail</h3>${eventsHTML(r)}`;
    }
    if (action === "report") await inspectReport(b.dataset.id);
    if (action === "download-report")
      saveBlob(
        new Blob([json(state.selected.record)], { type: "application/json" }),
        `${state.selected.id}.json`,
      );
    if (action === "compare-help") compareHelp(b.dataset.id);
    if (action === "load-help") loadHelp();
    if (action === "load-report") await inspectLoadTest(b.dataset.id);
    if (action === "provider-setup") await providerSetup();
    if (action === "download-provider-config" && state.providerConfiguration)
      saveBlob(
        new Blob([json(state.providerConfiguration) + "\n"], {
          type: "application/json",
        }),
        "targets.json",
      );
  } catch (error) {
    notify(error.message, true);
  } finally {
    b.disabled = (action === "env-stop" &&
      (environmentPoll?.stopping || environmentPoll?.report.execution?.state === "stopping")) ||
      (action === "env-run" && (state.environmentPreview?.started || state.environmentPreview?.needsReview));
  }
});
function busy(form, value) {
  form.dataset.busy = String(value);
  form.querySelectorAll("button").forEach((b) => (b.disabled = value));
}
document.querySelectorAll("dialog").forEach((d) =>
  d.addEventListener("cancel", (e) => {
    if (d.querySelector('form[data-busy="true"]')) e.preventDefault();
  }),
);
$("#action-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  if (form.dataset.busy === "true") return;
  busy(form, true);
  form.querySelector(".form-error").textContent = "";
  try {
    await submitAction();
    $("#action-dialog").close();
  } catch (error) {
    form.querySelector(".form-error").textContent = error.message;
    focusInvalidField(error);
  } finally {
    busy(form, false);
  }
});
$("#detail-dialog").addEventListener("close", () => {
  managedOpening++;
  stopManagedPolling();
  stopEnvironmentPolling();
  stopInferenceRecovery();
  for (const selector of ["#trace-key-secret", "#inference-key-secret", "#comparison-openai-key", "#comparison-anthropic-key"]) {
    const secret = $(selector);
    if (secret) { secret.value = ""; secret.remove(); }
  }
});
function disconnect(announce = true) {
  managedOpening++;
  stopManagedPolling();
  state.inference.controller?.abort();
  cancelInferencePaint();
  stopTraceWatch();
  stopCompanyConnection();
  stopEnvironmentPolling();
  stopInferenceRecovery();
  clearTimeout(sessionTimer);
  state.epoch++;
  Object.assign(state, {
    token: "",
    session: null,
    reopeningSession: false,
    sessionIssue: "",
    connectionIssue: "",
    workspace: null,
    consoleLists: newConsoleLists(),
    filter: "",
    plans: [],
    trainingDrafts: { items: [], errors: [], truncated: false },
    managed: newManagedState(),
    trainingRecords: newTrainingRecords(),
    modelInventory: newModelInventory(),
    corrections: [],
    capabilities: [],
    reports: [],
    loadTests: [],
    policies: [],
    scorecards: [],
    profiles: [],
    endpoints: [],
    inferenceRequests: [],
    inferenceAliases: {items: [], errors: [], next_cursor: null},
    environments: { items: [], errors: [] },
    environmentReports: [],
    environmentWorker: null,
    environmentPreview: null,
    traces: { items: [], next_cursor: null },
    traceDelivery: null,
    traceRetention: null,
    traceLive: newTraceLiveState(),
    traceEnvironmentPreview: null,
    traceCredentials: { items: [], errors: [] },
    inference: newInferenceState(),
    providerConfiguration: null,
    providerDraft: null,
    selected: null,
    updated: null,
    schemas: {},
    apiPaths: {},
    apiExample: null,
  });
  submitAction = null;
  document.querySelectorAll("dialog").forEach((d) => d.close());
  document.querySelectorAll("form").forEach((f) => f.reset());
  $("#detail-content").textContent = "";
  $("#action-fields").textContent = "";
  $("#search-results").textContent = "";
  $("#snapshot-options").textContent = "";
  $("#file-label").textContent = "Choose a file or paste records below.";
  render();
  if (announce) notify("Disconnected. Token and loaded records cleared.");
}
$("#connect").addEventListener("click", () => {
  if (state.session) $("#signout-dialog").showModal();
  else if (state.token) disconnect();
  else requireConnection();
});
$("#confirm-signout").addEventListener("click", () => {
  disconnect(false);
  location.assign("/cdn-cgi/access/logout");
});
$("#connect-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  busy(form, true);
  form.querySelector(".form-error").textContent = "";
  stopCompanyConnection();
  clearTimeout(sessionTimer);
  state.epoch++;
  state.session = null;
  state.connectionIssue = "";
  state.sessionIssue = "";
  state.token = form.elements.token.value;
  form.elements.token.value = "";
  try {
    await refresh();
    $("#connect-dialog").close();
    notify("Connected.");
  } catch (error) {
    state.token = "";
    form.querySelector(".form-error").textContent = error.message;
  } finally {
    busy(form, false);
  }
});
$("#refresh").addEventListener("click", async (event) => {
  if (!requireConnection()) return;
  const b = event.currentTarget;
  b.disabled = true;
  try {
    await refresh();
    notify("Workspace refreshed.");
  } catch (error) {
    notify(error.message, true);
  } finally {
    b.disabled = false;
  }
});
$("#source-file").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  try {
    if (file.size > 1048576)
      throw new Error(
        "Choose a file up to 1 MiB. Use the CLI for larger exports.",
      );
    $('#import-form textarea[name="content"]').value = await file.text();
    $('#import-form select[name="kind"]').value = file.name
      .toLowerCase()
      .endsWith(".csv")
      ? "erp_csv"
      : "erp_jsonl";
    $("#file-label").textContent = file.name;
  } catch (error) {
    notify(error.message, true);
  }
});
async function submitData(event, build = false) {
  event.preventDefault();
  const form = event.target;
  if (form.dataset.busy === "true") return;
  busy(form, true);
  form.querySelector(".form-error").textContent = "";
  const fd = new FormData(form),
    v = Object.fromEntries(fd);
  try {
    let body, path;
    if (build) {
      const ids = fd.getAll("snapshot_ids");
      if (!ids.length) throw new Error("Select at least one source snapshot.");
      body = {
        name: v.name,
        snapshot_ids: ids,
        input_field: v.input_field,
        target_field: v.target_field,
        group_field: v.group_field,
        metric: v.metric,
        train_fraction: Number(v.train_fraction),
        dev_fraction: Number(v.dev_fraction),
        split_seed: v.split_seed,
      };
      if (v.rejected_field.trim())
        body.rejected_field = v.rejected_field.trim();
      path = "/v1/data/datasets";
    } else {
      body = {
        ...v,
        principals: v.principals
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
        include_fields: v.include_fields
          .split(",")
          .map((x) => x.trim())
          .filter(Boolean),
        approved_for_training_and_evaluation: form.elements.approved.checked,
      };
      delete body.approved;
      path = "/v1/data/imports";
    }
    const result = await post(path, body);
    form.closest("dialog").close();
    if (!build) {
      form.reset();
      $("#file-label").textContent = "Choose a file or paste records below.";
    }
    await refresh();
    state.dataTab = build ? "datasets" : "snapshots";
    navigate("data");
    await inspectArtifact(build ? "datasets" : "snapshots", result.id);
    notify(build ? "Dataset built and validated." : "Source imported.");
  } catch (error) {
    form.querySelector(".form-error").textContent =
      error.message +
      (build && error.message.includes("bounded nonempty text")
        ? " Choose JSON structure if your expected answers are objects or arrays."
        : "");
  } finally {
    busy(form, false);
  }
}
$("#import-form").addEventListener("submit", (e) => submitData(e));
$("#build-form").addEventListener("submit", (e) => submitData(e, true));
document.addEventListener("input", (event) => {
  if (event.target.id !== "table-filter") return;
  state.filter = event.target.value;
  const table = $("#filtered-table");
  if (["data", "environments", "evals"].includes(state.page)) paintConsoleList();
  else if (state.page === "reviews") table.innerHTML = reviewTable();
  else if (state.page === "traces") table.innerHTML = traceTable();
  else if (state.page === "training") paintManagedList();
  else {
    const kind = { training: "training", evals: "evaluation", models: "model" }[
      state.page
    ];
    table.innerHTML = planTable(
      filtered(plansOf(kind), (p) => `${p.spec.name} ${p.id} ${p.status}`),
    );
  }
});
document.addEventListener("change", event => {
  const key = event.target.dataset.consoleFilter;
  const view = state.consoleLists[state.page];
  if (!state.workspace || !key || !view || !Object.hasOwn(view, key) || key === "tab") return;
  view[key] = event.target.value;
  paintConsoleList();
});
$("#search").addEventListener("click", showSearch);
$("#search-input").addEventListener("input", renderSearch);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    $("#sidebar").classList.remove("open");
    $("#menu-toggle").setAttribute("aria-expanded", "false");
  }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
    e.preventDefault();
    if (!document.querySelector("dialog[open]")) showSearch();
  }
});
$("#menu-toggle").addEventListener("click", () => {
  const open = $("#sidebar").classList.toggle("open");
  $("#menu-toggle").setAttribute("aria-expanded", String(open));
});
function setSidebarCompact(compact) {
  document.body.classList.toggle("sidebar-compact", compact);
  const toggle = $("#sidebar-collapse"), label = compact ? "Expand sidebar" : "Collapse sidebar";
  toggle.setAttribute("aria-expanded", String(!compact));
  toggle.setAttribute("aria-label", label);
  toggle.title = label;
}
$("#sidebar-collapse").addEventListener("click", () => {
  const compact = !document.body.classList.contains("sidebar-compact");
  setSidebarCompact(compact);
  // Layout only; no workspace data or credentials are persisted.
  try { localStorage.setItem("faraday.sidebar.compact", String(compact)); } catch {}
});
try { setSidebarCompact(localStorage.getItem("faraday.sidebar.compact") === "true"); } catch {}
document.addEventListener("click", (e) => {
  if (!e.target.closest(".sidebar,#menu-toggle")) {
    $("#sidebar").classList.remove("open");
    $("#menu-toggle").setAttribute("aria-expanded", "false");
  }
});
document.querySelector(".brand").addEventListener("click", (e) => {
  e.preventDefault();
  navigate("overview");
});
$("#action-form").addEventListener("input", rememberProviderDraft);
$("#action-form").addEventListener("change", (event) => {
  if (event.currentTarget.dataset.managedRun === "true") {
    updateManagedRunFields();
    return;
  }
  if (event.currentTarget.dataset.learningDraft === "true") {
    updateLearningDraftFields();
    return;
  }
  if (event.currentTarget.dataset.traceCapture === "true")
    updateTraceCaptureFields();
  if (event.currentTarget.dataset.traceCredential === "true")
    updateTraceCredentialFields();
  if (event.currentTarget.dataset.providerSetup === "true") {
    rememberProviderDraft();
    updateProviderFields();
    return;
  }
  if (event.target.name === "method") updateTrainingFields();
  if (["method", "prepared_dataset"].includes(event.target.name))
    usePreparedDataset().catch((e) => notify(e.message, true));
  if (event.target.name === "compute_setup") {
    if (event.target.value.startsWith("profile:")) {
      const profile = state.profiles.find(
        (p) => `profile:${p.id}` === event.target.value,
      )?.content;
      if (!profile) return;
      const form = event.currentTarget,
        kind = form.dataset.planKind;
      const values = {
        image:
          profile[
            {
              model: "serving_image",
              training: "training_image",
              evaluation: "evaluation_image",
            }[kind]
          ] || "",
        base_model_pvc: "base-model",
        base_model_path: "/models/base",
        model_pvc: "model",
        model_path: "/models/model",
        dataset_pvc: "dataset",
        output_pvc: "trained-model",
        api_key_secret: "inference-key",
        reward_model_pvc: "reward-model",
        reward_model_path: "/rewards/model",
      };
      for (const [key, value] of Object.entries(values))
        if (form.elements[key]) form.elements[key].value = value;
      notify(
        "Compute setup selected. Inputs must be staged at the configured paths before a run.",
      );
      return;
    }
    const setup = state.plans.find((p) => p.id === event.target.value)?.spec;
    if (!setup) return;
    const form = event.currentTarget;
    for (const key of [
      "image",
      "base_model_pvc",
      "base_model_path",
      "model_pvc",
      "model_path",
      "dataset_pvc",
      "output_pvc",
      "api_key_secret",
      "reward_model_pvc",
      "reward_model_path",
      "reward_model_sha256",
    ])
      if (form.elements[key] && setup[key])
        form.elements[key].value = setup[key];
    for (const [key, value] of Object.entries(setup.resources || {}))
      if (form.elements[`resources.${key}`])
        form.elements[`resources.${key}`].value = value;
    notify(
      "Compute settings copied. Check them in advanced settings before creating the plan.",
    );
    return;
  }
  if (event.target.name !== "existing_model") return;
  const plan = state.plans.find((p) => p.id === event.target.value);
  if (!plan) return;
  const form = event.currentTarget;
  form.elements.target_namespace.value = plan.namespace;
  form.elements.target_service.value = plan.spec.name;
  form.elements.served_model_name.value = plan.spec.served_model_name;
});
$("#build-form").addEventListener("change", (event) => {
  if (event.target.name === "snapshot_ids")
    suggestFields().catch((e) => notify(e.message, true));
});
document.addEventListener(
  "invalid",
  (event) => {
    // Required operator settings must be visible when native validation focuses them.
    const details = event.target.closest("details");
    if (details) details.open = true;
  },
  true,
);
window.addEventListener("hashchange", () => {
  navigate(location.hash.slice(1) || "overview", false);
});
document.addEventListener("visibilitychange", traceWatchLifecycle);
window.addEventListener("online", traceWatchLifecycle);
window.addEventListener("offline", traceWatchLifecycle);
document.querySelectorAll("dialog").forEach(d => d.addEventListener("close", traceWatchLifecycle));
state.page = location.hash.slice(1) || "overview";
render();
connectCompanySession();
