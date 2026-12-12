"use strict";

// Per Datta, Compute build chat, 9 December 2026: keep saved weights, measured
// results and inference easy to reach, with River's console as a UX reference.
function newModelInventory() {
  return {items: [], errors: [], next_cursor: null, query: "", checked_at: null,
    loaded: false, loading: false, error: "", request: 0};
}
let modelSearchTimer;
const modelServingLabels = {serving: "Serving", not_serving: "Not serving", expired: "Serving ended",
  source_blocked: "Access blocked", controller_unavailable: "Compute offline", paused: "Paused",
  credentials_unavailable: "Credentials missing", budget_unavailable: "Budget unavailable",
  request_limit: "Request limit", busy: "Busy", unavailable: "Unavailable"};
function modelEvaluation(m) {
  const e = m.evaluation;
  return e ? badge(`${e.passed} / ${e.total} passed`, e.gate_passed ? "good" : "bad")
    : `<span class="muted">${m.kind === "reward-model" ? "Reward model" : "Not evaluated"}</span>`;
}
function modelInventoryTable() {
  const s = state.modelInventory;
  if (!s.items.length) {
    if (s.loading || !s.loaded && !s.error) return '<div class="model-empty" role="status">Loading models…</div>';
    if (s.error || s.errors.length) return '<div class="model-empty">Models could not be loaded completely.</div>';
    return empty(s.query ? "No matching models" : "No trained models yet",
      s.query ? "Search by name, base model or run ID." : "Your weights and evaluation results will appear here after training.",
      s.query ? "" : button("View training", "page", 'data-id="training"'));
  }
  return `<div class="table-wrap"><table class="model-inventory-table"><thead><tr><th>Model</th><th>Method</th><th>Evaluation</th><th>Inference</th><th>Updated</th></tr></thead><tbody>${s.items.map(m => `<tr><td><button class="table-name" data-action="owned-open" data-id="${esc(m.id)}">${esc(m.name)}</button><small class="model-base">${esc(m.base_model)}${m.source.evidence_kind === "synthetic" ? ' · Synthetic data' : ''}</small></td><td data-label="Method">${esc({sft: "SFT · LoRA", dpo: "DPO · LoRA", reward: "Reward model", grpo: "Reward-based RL"}[m.method] || m.method)}</td><td data-label="Evaluation">${modelEvaluation(m)}</td><td data-label="Inference">${badge(m.access.allowed ? modelServingLabels[m.serving.state] || "Unavailable" : "Access blocked", m.serving.available ? "good" : "")}</td><td class="muted" data-label="Updated">${esc(date(m.updated_at))}</td></tr>`).join("")}</tbody></table></div>`;
}
function modelInventoryStatus() {
  const s = state.modelInventory;
  return (s.error ? `<p class="alert-box">${esc(s.error)}</p>` : "") +
    (s.errors.length ? `<p class="alert-box">${s.errors.length} model records could not be verified on this page. An operator needs to check storage.</p>` : "");
}
function modelInventoryFooter() {
  const s = state.modelInventory;
  return `<span role="status">${s.loading ? "Loading…" : s.checked_at ? `${s.items.length} ${s.items.length === 1 ? "model" : "models"} shown · Checked ${esc(timestamp(s.checked_at))}` : ""}</span>` +
    (s.next_cursor ? button("Load more", "owned-more", s.loading ? "disabled" : "") : "");
}
function modelInventoryPage() {
  const s = state.modelInventory;
  return heading("Models", "", button("Inference", "page", 'data-id="inference"') +
    (state.managed.catalog?.available ? button(`${icon("plus")} New run`, "managed-new", state.managed.pending ? "disabled" : "", "primary") : button("View training", "page", 'data-id="training"', "primary"))) +
    `<div class="toolbar"><h2 class="model-section-title">Trained models</h2><div class="model-filter"><label class="sr-only" for="model-search">Find a model</label><input id="model-search" class="filter-input" type="search" maxlength="120" placeholder="Find a model" value="${esc(s.query)}" />${button("Refresh", "owned-refresh")}</div></div><div id="model-inventory-status" role="status">${modelInventoryStatus()}</div><div id="model-inventory-table" class="panel" aria-busy="${s.loading}">${modelInventoryTable()}</div><div id="model-inventory-footer" class="model-inventory-footer">${modelInventoryFooter()}</div>` +
    `<details class="detail-section managed-advanced"><summary>Advanced serving plans</summary><div class="button-row">${button("New serving plan", "new-plan", 'data-kind="model"')}</div>${planTable(plansOf("model"))}</details>`;
}
function paintModelInventory() {
  if (state.page !== "models" || !state.workspace || !connected()) return;
  $("#model-inventory-status").innerHTML = modelInventoryStatus();
  $("#model-inventory-table").innerHTML = modelInventoryTable();
  $("#model-inventory-table").setAttribute("aria-busy", String(state.modelInventory.loading));
  $("#model-inventory-footer").innerHTML = modelInventoryFooter();
}
function validateInventoryModel(m) {
  if (!m || !/^[a-f0-9]{32}$/.test(m.id) || !m.source || !m.access || !m.serving ||
      typeof m.name !== "string" || typeof m.serving.available !== "boolean")
    throw Error("Model response is incomplete. Refresh to try again.");
  return m;
}
async function refreshModelInventory(append = false) {
  const s = state.modelInventory, epoch = state.epoch, query = s.query.trim();
  const before = append ? s.next_cursor : null;
  if (append && (!before || s.loading || s.error)) return;
  const request = ++s.request;
  const current = () => epoch === state.epoch && s === state.modelInventory && request === s.request && connected();
  s.loading = true; s.error = ""; paintModelInventory();
  try {
    const page = await api(`/v1/trained-models?limit=50&query=${encodeURIComponent(query)}${before ? `&before=${before}` : ""}`);
    if (!current()) return;
    if (!Array.isArray(page?.items) || !Array.isArray(page.errors) || page.query !== query ||
        page.next_cursor !== null && (!Number.isInteger(page.next_cursor) || page.next_cursor < 1))
      throw Error("Incomplete inventory response");
    page.items.forEach(validateInventoryModel);
    s.items = [...new Map([...(append ? s.items : []), ...page.items].map(m => [m.id, m])).values()];
    s.errors = append ? [...s.errors, ...page.errors] : page.errors;
    s.next_cursor = page.next_cursor; s.checked_at = page.checked_at; s.loaded = true;
  } catch {
    if (current()) s.error = s.items.length
      ? "Refresh failed. Showing the last saved list; open a model to check its current status."
      : "Models could not be loaded. Refresh to try again.";
  } finally {
    if (current()) { s.loading = false; paintModelInventory(); }
  }
}
function syncModelInventory() {
  const s = state.modelInventory;
  if (state.page === "models" && state.workspace && connected() && !s.loaded && !s.loading && !s.error)
    refreshModelInventory();
}
function searchModelInventory(query) {
  clearTimeout(modelSearchTimer);
  const s = state.modelInventory;
  // Invalidate in-flight reads immediately, before the debounce starts.
  Object.assign(s, {query, items: [], errors: [], next_cursor: null, checked_at: null,
    loaded: false, loading: true, error: "", request: s.request + 1});
  paintModelInventory();
  modelSearchTimer = setTimeout(() => {
    if (s !== state.modelInventory) return;
    s.loading = false;
    if (state.page === "models" && connected()) refreshModelInventory();
  }, 250);
}
async function inspectOwnedModel(id) {
  const epoch = state.epoch, opening = ++managedOpening;
  const m = validateInventoryModel(await api(`/v1/trained-models/${encodeURIComponent(id)}`));
  if (epoch !== state.epoch || opening !== managedOpening || !connected()) return;
  state.selected = {type: "trained-model", id: m.id, record: m};
  const canServe = m.access.allowed && m.phase === "stopped" && m.evaluation?.gate_passed &&
    !m.serving_session && !m.serving_from && m.kind === "causal-lm" &&
    state.managed.catalog?.available && state.managed.catalog.execution === "aws-sagemaker";
  showDetail(m.name, m.base_model,
    `<div class="managed-status">${modelEvaluation(m)}${badge(modelServingLabels[m.serving.state] || "Unavailable", m.serving.available ? "good" : "")}</div>` +
    `<div class="button-row model-actions">${m.serving_session ? button("View session", "managed-open", `data-id="${esc(m.serving_session)}"`) : canServe ? button("Serve again", "managed-serve", `data-id="${m.id}"`, "primary") : ""}${button("Model files", "managed-files", `data-id="${m.id}" ${m.access.allowed ? "" : "disabled"}`, canServe ? "" : "primary")}${m.serving.available ? button("Try model", "owned-inference", `data-id="${m.id}"`) : ""}${button("View run", "managed-open", `data-id="${m.id}"`)}</div>` +
    (!m.access.allowed ? `<p class="alert-box">${esc(m.access.detail)}</p>` : "") +
    kv([["Method", esc(managedMethods[m.method] || m.method)], ["Data", `${esc(m.source.name)} · ${esc(labelStatus(m.source.evidence_kind))}`],
      ["Training", m.training.steps ? `${esc(m.training.steps)} steps` : "Unrecorded"],
      ["Serving lease", m.serving.available && m.serving.expires_at ? esc(timestamp(m.serving.expires_at * 1000)) : "Not serving"]]) +
    `<div id="managed-run-files"></div><details class="detail-section"><summary>Model identity</summary>${kv([["Run", `<code>${m.id}</code>`], ["Weights SHA-256", `<code>${esc(m.model_sha256)}</code>`], ["Manifest SHA-256", `<code>${esc(m.artifact_sha256)}</code>`]])}<p class="hint">Source approval checked ${esc(timestamp(m.checked_at))}. Model files are verified when opened.</p></details>`);
}
async function modelInventoryAction(action, b) {
  if (action === "owned-refresh") return refreshModelInventory();
  if (action === "owned-more") return refreshModelInventory(true);
  if (action === "owned-open") return inspectOwnedModel(b.dataset.id);
  if (action === "owned-inference") {
    const epoch = state.epoch, view = state.selected;
    if (state.inference.pending) throw Error("Finish the current inference request first.");
    const m = validateInventoryModel(await api(`/v1/trained-models/${encodeURIComponent(b.dataset.id)}`));
    if (epoch !== state.epoch || state.selected !== view || !connected()) return;
    if (!m.serving.available) throw Error("This model is not available for inference. Refresh its status.");
    await refreshInference();
    if (epoch !== state.epoch || state.selected !== view || !connected()) return;
    state.inference.stream = false;
    resetInferenceConversation(m.serving.model);
    navigate("inference");
  }
}
document.addEventListener("input", event => {
  if (event.target.id === "model-search") searchModelInventory(event.target.value);
});
