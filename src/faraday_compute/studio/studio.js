"use strict";
const $ = (selector) => document.querySelector(selector);
const escapeHTML = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const state = {
  token: "",
  page: "overview",
  workspace: null,
  plans: [],
  selected: null,
};
const names = {
  overview: "Overview",
  data: "Company data",
  evals: "Evaluations",
  models: "Models",
  deployment: "Private deployment",
  developer: "Developer tools",
};
let noticeTimer;
function notify(message, error = false) {
  clearTimeout(noticeTimer);
  const n = $("#notice");
  n.textContent = message;
  n.className = "notice" + (error ? " error" : "");
  n.hidden = false;
  noticeTimer = setTimeout(() => (n.hidden = true), 8000);
}
async function api(path, options = {}) {
  if (!state.token) throw new Error("Connect your workspace first.");
  const response = await fetch(path, {
    ...options,
    headers: {
      Authorization: `Bearer ${state.token}`,
      "Content-Type": "application/json",
      ...options.headers,
    },
    cache: "no-store",
    signal: AbortSignal.timeout(30000),
  });
  if (!response.ok) {
    let body = {};
    try {
      body = await response.json();
    } catch {}
    const detail = body.detail;
    throw new Error(
      response.status === 401
        ? "Token not accepted. Check the operator token for this instance."
        : typeof detail === "string"
          ? detail
          : `Request failed (${response.status}). Check the fields and try again.`,
    );
  }
  return options.blob ? response.blob() : response.json();
}
function artifacts(kind) {
  return (state.workspace?.artifacts || []).filter((a) => a.kind === kind);
}
function heading(eyebrow, title, description, action = "") {
  return `<div class="page-heading"><div><p class="eyebrow">${eyebrow}</p><h1>${title}</h1><p>${description}</p></div>${action}</div>`;
}
function stat(label, value, note) {
  return `<div class="stat"><div class="stat-label">${label}</div><div class="stat-value">${escapeHTML(value)}</div><div class="stat-note">${note}</div></div>`;
}
function empty(title, copy, action = "") {
  return `<div class="empty"><div class="empty-symbol">◇</div><h3>${title}</h3><p>${copy}</p>${action}</div>`;
}
function badge(text, kind = "neutral") {
  return `<span class="badge ${kind}">${escapeHTML(text)}</span>`;
}
function requireConnection() {
  if (state.token) return true;
  $("#connect-dialog").showModal();
  return false;
}
function table(items) {
  if (!items.length)
    return empty(
      "Your data starts here",
      "Import approved examples, or explore the complete flow with a synthetic ERP dataset.",
      '<button class="secondary" data-action="demo">Try synthetic example</button>',
    );
  return `<div class="table-wrap"><table><thead><tr><th>NAME / VERSION</th><th>TYPE</th><th>RECORDS</th><th>EVIDENCE</th><th></th></tr></thead><tbody>${items.map((a) => `<tr><td><button class="row-button" data-action="artifact" data-kind="${a.kind}" data-id="${a.id}">${escapeHTML(a.name)}</button><small>${a.id.slice(0, 12)} · ${escapeHTML(a.project)}</small></td><td>${a.kind === "snapshots" ? escapeHTML(a.source_kind) : "Training + evals"}</td><td>${Object.values(a.counts).reduce((n, v) => n + (v || 0), 0)}</td><td>${badge(a.evidence_kind, a.evidence_kind === "synthetic" ? "synthetic" : "")}</td><td><button class="text-button" data-action="artifact" data-kind="${a.kind}" data-id="${a.id}">Inspect →</button></td></tr>`).join("")}</tbody></table></div>`;
}
function overview() {
  const sources = artifacts("snapshots"),
    sets = artifacts("datasets");
  return (
    heading(
      "OWN YOUR INTELLIGENCE",
      "Your company's intelligence, in your hands.",
      "From company data to evaluated models. Keep the expertise, choose your infrastructure.",
      '<button class="primary" data-action="import">+ Import company data</button>',
    ) +
    `<section class="hero"><div class="hero-copy"><p class="eyebrow">START WITH ONE USEFUL WORKFLOW</p><h2>A custom model starts with your best examples.</h2><p>Bring approved ERP exports, code and documents. Build an independent test set before you spend on training.</p><div class="button-row"><button class="primary" data-action="demo">Try synthetic example →</button><button class="secondary" data-page="developer">Use the CLI</button></div></div><div class="flow-art" aria-label="Company data to reviewed dataset to owned model"><div class="flow-row"><div class="flow-node">ERP exports</div><div class="flow-node">Git + docs</div></div><div class="flow-arrow">↓</div><div class="flow-row"><div class="flow-node dark">REVIEWED DATA + EVALS</div></div><div class="flow-arrow">↓</div><div class="flow-row"><div class="flow-node">Your model</div><span>→</span><div class="flow-node">Your cloud</div></div></div></section>` +
    `<div class="stats">${stat("Source snapshots", sources.length, "Versioned and traceable")}${stat("Prepared datasets", sets.length, "Training and test sets separated")}${stat("Evaluation plans", state.plans.filter((p) => p.spec.kind === "evaluation").length, "Saved plans, not measured results")}${stat("Deployment mode", state.workspace?.apply_enabled ? "Enabled" : "Plan only", state.workspace?.cluster_configured ? "Cluster context configured" : "No cluster selected")}</div>` +
    `<div class="two-col"><section><div class="section-title"><h3>Your path to a private model</h3><span class="small-caps">4 STEPS</span></div><div class="panel"><div class="step"><span class="step-num">1</span><div><h3>Connect approved company data</h3><p>ERP exports now. Git and documents through the CLI.</p></div><button class="text-button" data-action="import">Import →</button></div><div class="step"><span class="step-num">2</span><div><h3>Build a trustworthy evaluation set</h3><p>Keep related business examples in the same split.</p></div><button class="text-button" data-action="build">Prepare →</button></div><div class="step"><span class="step-num">3</span><div><h3>Find the smallest model that works</h3><p>Compare quality and total cost before fine-tuning.</p></div>${badge("CLI workflow")}</div><div class="step"><span class="step-num">4</span><div><h3>Run in your private infrastructure</h3><p>Review deployment and network readiness.</p></div><button class="text-button" data-page="deployment">View →</button></div></div></section><section><div class="section-title"><h3>Ownership is part of the workflow</h3></div><div class="card card-subtle"><h2>Keep the useful parts.</h2><p>Export your datasets, evals, reviewed expertise and model artifacts. Your work should survive a change of base model.</p><p>Source snapshots and dataset preparation are ready here. GPU runs and production deployment need separate validation.</p><button class="text-button" data-page="developer">Explore the developer tools →</button></div></section></div>`
  );
}
function dataPage() {
  return (
    heading(
      "COMPANY DATA",
      "Make your expertise usable.",
      "Version approved examples, preserve their source, and keep the test set independent.",
      '<div class="button-row"><button class="secondary" data-action="build">Prepare dataset</button><button class="primary" data-action="import">+ Import source</button></div>',
    ) +
    `<div class="section-title"><h3>Source snapshots</h3><span class="small-caps">${artifacts("snapshots").length} ARTIFACTS</span></div><div class="panel">${table(artifacts("snapshots"))}</div><div class="section-title"><h3>Training and evaluation datasets</h3><span class="small-caps">${artifacts("datasets").length} ARTIFACTS</span></div><div class="panel">${table(artifacts("datasets"))}</div><p class="inline-note">Imports go only to this Faraday instance. Review data rights before importing. Synthetic examples stay labeled as synthetic.</p>`
  );
}
function planTable(kind) {
  const plans = state.plans.filter((p) => p.spec.kind === kind);
  return plans.length
    ? `<div class="table-wrap"><table><thead><tr><th>PLAN</th><th>STATE</th><th>CREATED</th><th></th></tr></thead><tbody>${plans.map((p) => `<tr><td>${escapeHTML(p.spec.name)}<small>${p.id.slice(0, 12)}</small></td><td>${badge(p.status)}</td><td>${escapeHTML(p.created_at.slice(0, 10))}</td><td><button class="text-button" data-action="plan" data-id="${p.id}">Review →</button></td></tr>`).join("")}</tbody></table></div>`
    : empty(
        kind === "evaluation"
          ? "No evaluation plans yet"
          : "No model plans yet",
        "Use the developer tools to create a reviewed plan. A saved plan does not mean a workload has run.",
        '<button class="secondary" data-page="developer">Open developer tools →</button>',
      );
}
function evalPage() {
  return (
    heading(
      "EVALUATE BEFORE YOU TRAIN",
      "Prove what improves the work.",
      "Use the same cases and context across models. Choose quality thresholds before the final test.",
      '<button class="primary" data-action="build">Prepare an evaluation set</button>',
    ) +
    `<div class="panel">${table(artifacts("datasets"))}</div><div class="section-title"><h3>Evaluation plans</h3>${badge("Measured results via CLI")}</div><div class="panel">${planTable("evaluation")}</div><p class="inline-note">Dataset checks establish data separation, not model quality. Real-model benchmarks and cost comparisons are the next delivery milestone.</p>`
  );
}
function modelPage() {
  return (
    heading(
      "CUSTOM MODELS",
      "Train only when the evidence supports it.",
      "Start with prompted and retrieval baselines, then adapt a small open model with approved data.",
    ) +
    `<div class="two-col"><div class="card"><p class="eyebrow">PRIVATE PATH</p><h2>TRL + PEFT → vLLM</h2><p>SFT and DPO adapters, customer-owned weights, and private serving plans. Training runs stay explicit and bounded.</p><button class="secondary" data-page="developer">View training commands →</button></div><div class="card"><p class="eyebrow">OPTIONAL BACKEND · PLANNED</p><h2>Tinker recipe integration</h2><p>Reuse managed training where policy allows it. Strict-private workloads use customer-controlled compute.</p><a class="text-button" href="https://github.com/thinking-machines-lab/tinker-cookbook" target="_blank" rel="noreferrer">Explore the public cookbook ↗</a></div></div><div class="section-title"><h3>Serving plans</h3></div><div class="panel">${planTable("model")}</div><div class="section-title"><h3>Training plans</h3></div><div class="panel">${planTable("training")}</div>`
  );
}
function deploymentPage() {
  const w = state.workspace;
  return (
    heading(
      "YOUR INFRASTRUCTURE",
      "Private by deployment. Verified by evidence.",
      "Review your customer-cluster configuration before any workload is submitted.",
    ) +
    `<div class="two-col"><div class="card"><h2>Instance readiness</h2><div class="readiness"><span>Workspace connection</span>${badge(w ? "Connected" : "Not connected", w ? "" : "neutral")}</div><div class="readiness"><span>Cluster context configured</span>${badge(w?.cluster_configured ? "Configured" : "Not configured")}</div><div class="readiness"><span>Cluster writes</span>${badge(w?.apply_enabled ? "Enabled" : "Disabled")}</div><div class="readiness"><span>Network policy attestation</span>${badge(w?.network_policy_verified ? "Operator attested" : "Not attested")}</div><p class="inline-note">Configuration flags are not a live readiness check. Verify GPU, storage, TLS and network isolation on the target cluster.</p></div><div class="card"><p class="eyebrow">CUSTOMER-VPC PROFILE · P0</p><h2>One customer boundary.</h2><p>Kubernetes is the deployment contract. Keep artifacts, training, judges and inference inside the permitted network.</p><p>The complete installer, live network qualification and canary routing are in the prioritized backlog.</p><a class="text-button" href="https://github.com/Faraday-Cage-AI/faraday-compute/blob/codex/portable-company-learning/docs/customer-cluster.md" target="_blank" rel="noreferrer">Read the cluster guide ↗</a></div></div>`
  );
}
const snippets = {
  quickstart:
    "uv sync --locked --dev\nuv run faraday data demo .faraday/first-data-demo",
  sources:
    "uv run faraday data snapshot source.yaml\nuv run faraday data build dataset.yaml\nuv run faraday data verify datasets DATASET_SHA256",
  plans:
    "cp examples/training.yaml.template training.yaml\n# Edit image digest, model and data PVCs first.\nuv run faraday plan training.yaml\nuv run faraday show PLAN_ID\nuv run faraday render PLAN_ID",
  api:
    'curl -H "Authorization: Bearer $FARADAY_API_TOKEN" \\\n  ' +
    location.origin +
    "/v1/data/workspace",
};
function codeCard(title, key, description) {
  return `<div class="card"><div class="code-header"><h3>${title}</h3><button class="text-button" data-action="copy" data-key="${key}">Copy command</button></div><p>${description}</p><pre class="code">${escapeHTML(snippets[key])}</pre></div>`;
}
function developerPage() {
  return (
    heading(
      "CLI + API",
      "One workflow. Your preferred interface.",
      "The console, CLI and API use the same source artifacts and validation rules.",
      '<a class="secondary" href="/docs" target="_blank" rel="noreferrer">Open API reference ↗</a>',
    ) +
    `<div class="two-col">${codeCard("Try it without a GPU", "quickstart", "Create synthetic examples, version the source, and prepare independent test files.")}${codeCard("Use your approved data", "sources", "Local Git and document directories are available through source YAML files.")}${codeCard("Review a training plan", "plans", "Edit the template for your customer cluster. Planning never starts a paid run.")}${codeCard("Read workspace metadata", "api", "Use the operator token on this instance. Request contents are not sent to third-party analytics.")}</div><p class="inline-note">Repository: <a href="https://github.com/Faraday-Cage-AI/faraday-compute" target="_blank" rel="noreferrer">Faraday-Cage-AI/faraday-compute</a> · Model training and private deployment guides live with the code.</p>`
  );
}
function render() {
  const page = names[state.page] ? state.page : "overview";
  state.page = page;
  $("#page-name").textContent = names[page];
  $("#data-count").textContent = artifacts("snapshots").length;
  $("#connection").textContent = state.workspace
    ? state.workspace.tenant
    : "Disconnected";
  $("#connection").className =
    "connection" + (state.workspace ? " connected" : "");
  $("#connect").textContent = state.token ? "Disconnect" : "Connect workspace";
  document
    .querySelectorAll("nav [data-page]")
    .forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  const banner = state.token
    ? ""
    : '<div class="connection-banner">Connect your local instance to load artifacts and run the data workflow. No workspace data is loaded yet.</div>';
  const errors = state.workspace?.errors.length
    ? `<div class="connection-banner">${state.workspace.errors.length} artifact(s) failed integrity checks and cannot be used. Inspect the local store before continuing.</div>`
    : "";
  const limited = state.workspace?.truncated
    ? '<div class="connection-banner">Showing the first 200 artifacts. Use the CLI to inspect additional versions.</div>'
    : "";
  $("#main").innerHTML =
    banner +
    errors +
    limited +
    {
      overview,
      data: dataPage,
      evals: evalPage,
      models: modelPage,
      deployment: deploymentPage,
      developer: developerPage,
    }[page]();
}
async function refresh() {
  const [workspace, plans] = await Promise.all([
    api("/v1/data/workspace"),
    api("/v1/plans"),
  ]);
  state.workspace = workspace;
  state.plans = plans;
  render();
}
function navigate(page) {
  state.page = page;
  history.replaceState(null, "", `#${page}`);
  render();
  $("#main").focus();
}
function openBuild() {
  if (!requireConnection()) return;
  const sources = artifacts("snapshots").filter(
    (a) => a.source_kind === "erp_jsonl" || a.source_kind === "erp_csv",
  );
  if (!sources.length) {
    notify("Import an approved source or try the synthetic example first.");
    return;
  }
  $('#build-form select[name="snapshot_id"]').innerHTML = sources
    .map(
      (a) =>
        `<option value="${a.id}">${escapeHTML(a.name)} · ${a.id.slice(0, 10)}</option>`,
    )
    .join("");
  $("#build-dialog").showModal();
}
async function inspect(kind, id) {
  const manifest = await api(`/v1/data/artifacts/${kind}/${id}`);
  state.selected = { kind, id };
  $("#artifact-name").textContent =
    manifest.source?.name || manifest.spec?.name || "Artifact";
  const counts = manifest.counts,
    evidence = manifest.evidence_kind || manifest.source?.evidence_kind;
  $("#artifact-content").innerHTML =
    `${badge(evidence, evidence === "synthetic" ? "synthetic" : "")}<dl class="detail-kv"><dt>Content identity</dt><dd>${id}</dd><dt>Record count</dt><dd>${counts ? Object.values(counts).reduce((a, b) => a + b, 0) : manifest.record_count}</dd><dt>Project</dt><dd>${escapeHTML((manifest.policy || manifest.source?.policy).project)}</dd>${counts ? `<dt>Training / dev / test</dt><dd>${counts.train} / ${counts.dev} / ${counts.test}</dd><dt>Group / prompt overlap</dt><dd>${manifest.checks.group_overlap} / ${manifest.checks.normalized_prompt_overlap}</dd><dt>Metric</dt><dd>${escapeHTML(manifest.spec.metric)}</dd>` : ""}</dl>${counts ? '<p class="inline-note">Data checks passed. Real model quality has not been measured by this dataset build.</p>' : ""}<div class="section-title"><h3>Export your files</h3><button class="text-button" data-action="manifest">View manifest</button></div><div class="file-list">${["manifest.json", ...Object.keys(manifest.files)].map((name) => `<div class="file-row"><span>${name}</span><button class="text-button" data-action="download" data-file="${name}">Download ↓</button></div>`).join("")}</div><pre id="manifest-json" class="code" hidden></pre>`;
  $("#manifest-json").textContent = JSON.stringify(manifest, null, 2);
  $("#artifact-dialog").showModal();
}
document.addEventListener("click", async (event) => {
  const button = event.target.closest("button,a[data-page]");
  if (!button) return;
  if (button.hasAttribute("data-close")) {
    button.closest("dialog").close();
    return;
  }
  if (button.dataset.page) {
    navigate(button.dataset.page);
    return;
  }
  const action = button.dataset.action;
  if (!action) return;
  try {
    if (action === "import") {
      if (requireConnection()) $("#import-dialog").showModal();
      return;
    }
    if (action === "build") {
      openBuild();
      return;
    }
    button.disabled = true;
    if (action === "demo") {
      if (!requireConnection()) return;
      await api("/v1/data/demo", { method: "POST" });
      await refresh();
      navigate("data");
      notify(
        "Synthetic example ready. Inspect the dataset to see its splits and export files.",
      );
    }
    if (action === "artifact")
      await inspect(button.dataset.kind, button.dataset.id);
    if (action === "manifest")
      $("#manifest-json").hidden = !$("#manifest-json").hidden;
    if (action === "download") {
      const { kind, id } = state.selected,
        filename = button.dataset.file;
      const blob = await api(
        `/v1/data/artifacts/${kind}/${id}/files/${filename}`,
        { blob: true },
      );
      const url = URL.createObjectURL(blob),
        a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.append(a);
      a.click();
      a.remove();
      notify(`Export prepared: ${filename}`);
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    }
    if (action === "copy") {
      await navigator.clipboard.writeText(snippets[button.dataset.key]);
      notify("Command copied.");
    }
    if (action === "plan") {
      const p = state.plans.find((p) => p.id === button.dataset.id);
      $("#artifact-name").textContent = p.spec.name;
      $("#artifact-content").innerHTML =
        '<p>Saved deployment plan. Review the exact digest and manifests with the CLI before approving.</p><pre class="code"></pre>';
      $("#artifact-content pre").textContent = JSON.stringify(p, null, 2);
      $("#artifact-dialog").showModal();
    }
  } catch (error) {
    notify(error.message, true);
  } finally {
    button.disabled = false;
  }
});
$("#connect").addEventListener("click", () => {
  if (state.token) {
    state.token = "";
    state.workspace = null;
    state.plans = [];
    state.selected = null;
    $("#import-form").reset();
    $("#build-form").reset();
    $("#artifact-content").textContent = "";
    $("#file-label").textContent = "Or paste records below";
    render();
    notify("Disconnected. Token cleared from this tab.");
  } else $("#connect-dialog").showModal();
});
$("#refresh").addEventListener("click", async () => {
  if (!requireConnection()) return;
  try {
    await refresh();
    notify("Workspace refreshed.");
  } catch (error) {
    notify(error.message, true);
  }
});
$("#connect-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target,
    b = form.querySelector('[type="submit"]');
  b.disabled = true;
  form.querySelector(".form-error").textContent = "";
  state.token = form.elements.token.value;
  form.elements.token.value = "";
  try {
    await refresh();
    $("#connect-dialog").close();
    notify("Connected to your instance.");
  } catch (error) {
    state.token = "";
    form.querySelector(".form-error").textContent = error.message;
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
        "Choose a file smaller than 1 MiB, or use the CLI for larger exports.",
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
async function submitForm(event, build = false) {
  event.preventDefault();
  const form = event.target,
    b = form.querySelector('[type="submit"]'),
    v = Object.fromEntries(new FormData(form));
  b.disabled = true;
  form.querySelector(".form-error").textContent = "";
  try {
    let body, path;
    if (build) {
      body = {
        name: v.name,
        snapshot_ids: [v.snapshot_id],
        input_field: v.input_field,
        target_field: v.target_field,
        group_field: v.group_field,
        metric: v.metric,
      };
      if (v.rejected_field.trim())
        body.rejected_field = v.rejected_field.trim();
      path = "/v1/data/datasets";
    } else {
      body = {
        ...v,
        principals: v.principals
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        approved_for_training_and_evaluation: form.elements.approved.checked,
      };
      delete body.approved;
      path = "/v1/data/imports";
    }
    const result = await api(path, {
      method: "POST",
      body: JSON.stringify(body),
    });
    form.closest("dialog").close();
    if (!build) {
      form.reset();
      $("#file-label").textContent = "Or paste records below";
    }
    await refresh();
    navigate("data");
    notify(
      build
        ? "Dataset validated and ready to export."
        : "Source snapshot created. Next, prepare your dataset.",
    );
    if (build) await inspect("datasets", result.id);
  } catch (error) {
    form.querySelector(".form-error").textContent = error.message;
  } finally {
    b.disabled = false;
  }
}
$("#import-form").addEventListener("submit", (e) => submitForm(e));
$("#build-form").addEventListener("submit", (e) => submitForm(e, true));
state.page = location.hash.slice(1) || "overview";
render();

document.querySelector(".brand").addEventListener("click", (e) => {
  e.preventDefault();
  navigate("overview");
});
