"use strict";

// Per Datta, Compute build chat, 9 December 2026: keep saved weights, measured
// results and inference easy to reach, with River's console as a UX reference.
function newModelInventory() {
  return {items: [], errors: [], next_cursor: null, query: "", checked_at: null,
    loaded: false, loading: false, error: "", request: 0,
    sessionError: false, watching: false, sessionIndex: 0};
}
let modelSearchTimer, modelSessionTimer;
const modelServingLabels = {serving: "Serving", not_serving: "Not serving", expired: "Serving ended",
  source_blocked: "Access blocked", controller_unavailable: "Compute offline", paused: "Paused",
  credentials_unavailable: "Credentials missing", budget_unavailable: "Budget unavailable",
  request_limit: "Request limit", busy: "Busy", unavailable: "Unavailable"};
function modelEvaluation(m) {
  const e = m.evaluation;
  return e ? badge(`${e.passed} / ${e.total} passed`, e.gate_passed ? "good" : "bad")
    : `<span class="muted">${m.kind === "reward-model" ? "Reward model" : "Not evaluated"}</span>`;
}
function canStartModel(m) {
  return m.access.allowed && m.phase === "stopped" && m.evaluation?.gate_passed &&
    !m.serving_session && !m.serving_from && !m.serving.session_id && !m.serving.available &&
    m.kind === "causal-lm" && state.managed.catalog?.available &&
    state.managed.catalog.execution === "aws-sagemaker";
}
function sessionRank(m) {
  if (!m.access.allowed) return 3;
  const s = m.serving;
  if (s.available && (!s.expires_at || s.expires_at * 1000 > Date.now()) &&
      (!s.idle_expires_at || s.idle_expires_at * 1000 > Date.now())) return 0;
  return m.serving_session || m.serving.session_id ? 1 : 2;
}
function warmCost(s) {
  const rate = Number(s.hourly_usd);
  return Number.isFinite(rate) && rate > 0 ? "$" + (rate / 60).toFixed(3) + "/min" : "";
}
function modelSessionStatus(m) {
  const s = m.serving, rank = sessionRank(m);
  if (!m.access.allowed) return badge("Access blocked", "bad");
  if (rank === 0) {
    const detail = [];
    if (Number.isInteger(s.requests_remaining)) detail.push(`${s.requests_remaining} left`);
    if (warmCost(s)) detail.push(warmCost(s));
    if (s.idle_expires_at && s.idle_expires_at < s.expires_at) {
      detail.push("idle stop in " + Math.max(0, Math.ceil(s.idle_expires_at - Date.now()/1000)) + "s");
    } else if (s.expires_at) detail.push("ends " + new Date(s.expires_at * 1000).toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"}));
    return badge("Ready", "good") + (detail.length ? `<small class="model-base">${esc(detail.join(" · "))}</small>` : "");
  }
  const phase = {queued: "Queued", staging: "Checking weights", candidate: "Starting GPU", evaluating: "Evaluating"}[s.session_phase];
  const label = phase || (s.available ? "Serving ended" : modelServingLabels[s.state] || "Unavailable");
  const timing = canStartModel(m) && m.original_startup_ms > 0
    ? `<small class="model-base">First startup · ${Math.ceil(m.original_startup_ms / 1000)}s</small>` : "";
  return badge(label, "") + timing;
}
function modelBatchSize(m) {
  const s = m.serving;
  return sessionRank(m) === 0 && Number.isInteger(s.max_batch_size) && s.max_batch_size >= 2 &&
    s.in_flight === 0 && s.session_id && s.model === "managed-" + s.session_id
    ? Math.min(s.max_batch_size, 8) : 0;
}
function batchPrompts(text) {
  return text.split(/\r?\n/).filter(line => line.trim());
}
function batchReply(result, session, items) {
  if (result.model !== session.model || !Array.isArray(result.items) || result.items.length !== items.length)
    throw Error("Incomplete batch");
  return result.items.map((row, index) => {
    const text = row.choices?.[0]?.message?.content;
    if (row.id !== items[index].id || row.model !== session.model || typeof text !== "string")
      throw Error("Unmatched batch receipt");
    const ended = row.choices[0].finish_reason === "length" ? " · Output limit reached" : "";
    return '<div class="detail-section"><strong>Reply ' + (index + 1) + ended +
      '</strong><pre class="code">' + esc(text) + '</pre><small class="mono">' + esc(row.id) + '</small></div>';
  }).join("");
}
async function openModelBatch(id) {
  const epoch = state.epoch, token = ++managedOpening;
  const read = async () => validateInventoryModel(await api("/v1/trained-models/" + encodeURIComponent(id)));
  const m = await read();
  if (!connected() || state.epoch !== epoch || token !== managedOpening || state.page !== "models") return;
  const s = m.serving, max = modelBatchSize(m);
  if (!max || m.id !== id) throw Error("This session is busy or no longer available. Refresh Models.");
  let sent = false;
  const rate = warmCost(s);
  openForm("Run batch", m.name + " · Reuse running GPU" + (rate ? " · " + rate : ""), [
    {name:"prompts", label:"Prompts", type:"textarea", rows:6, required:true, maxLength:128000,
      placeholder:"Enter one prompt per line", hint:"2 to " + max + " prompts, one per line. Each reply has its own receipt."},
    {name:"max_tokens", label:"Output tokens per reply", type:"number", min:1, max:s.max_output_tokens,
      value:Math.min(96, s.max_output_tokens), required:true, step:1, advanced:true},
  ], "Run batch", async values => {
    const prompts = batchPrompts(values.prompts);
    if (sent) throw Error("Check the request receipts before starting a new batch.");
    if (prompts.length < 2 || prompts.length > max) throw Error("Enter 2 to " + max + " prompts.");
    const current = await read();
    if (!active() || current.id !== id || current.serving.session_id !== s.session_id ||
        modelBatchSize(current) < prompts.length) throw Error("Session changed or busy. No prompts sent.");
    if (input.value !== values.prompts) throw Error("Prompts changed. Review them before sending.");
    const items = prompts.map(prompt => ({prompt, id:crypto.randomUUID()}));
    sent = true;
    let content;
    try {
      const result = await api("/v1/inference/batches", {method:"POST", timeoutMs:130000,
        body:JSON.stringify({model:s.model, max_tokens:values.max_tokens, items})});
      content = batchReply(result, s, items);
    } catch {
      if (!active()) return;
      state.modelInventory.loaded = false;
      showDetail("Check batch receipts", m.name, '<p>Results could not be confirmed. Check Inference before submitting again.</p>' +
        items.map(item => '<p class="mono">' + esc(item.id) + '</p>').join(""));
      return;
    }
    if (!active()) return;
    state.modelInventory.loaded = false;
    showDetail("Batch results", m.name + " · " + items.length + " replies", content);
  });
  const form = $("#action-form"), submit = $("#action-submit"), input = form.elements.namedItem("prompts");
  const active = () => epoch === state.epoch && connected() && $("#action-dialog").open &&
    form.elements.namedItem("prompts") === input;
  const update = () => {
    if (form.dataset.busy === "true") return;
    const n = batchPrompts(input.value).length;
    submit.disabled = n < 2 || n > max || sent;
    const hold = (n * Number(s.request_hold_usd)).toFixed(6).replace(/0+$/, "").replace(/\.$/, "");
    submit.textContent = submit.disabled ? "Run batch" : "Run " + n + " prompts · $" + hold + " hold";
  };
  input.addEventListener("input", update);
  update();
}
function modelSessionAction(m) {
  const attrs = `data-id="${esc(m.id)}"`;
  if (sessionRank(m) === 0) return (modelBatchSize(m) ? button("Run batch", "owned-batch", attrs, "text-button") : "") +
    button("Try model", "owned-inference", attrs, "primary");
  const active = m.serving_session || m.serving.session_id;
  if (m.access.allowed && active) return button("View session", "managed-open", `data-id="${esc(active)}"`);
  if (canStartModel(m)) return button("Start inference", "managed-serve", attrs);
  return button("View model", "owned-open", attrs, "text-button");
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
  // Keep the server cursor intact while putting usable capacity first on this page.
  const items = s.items.slice().sort((a, b) => sessionRank(a) - sessionRank(b));
  return `<div class="table-wrap"><table class="model-inventory-table">
    <thead><tr><th>Model</th><th>Method</th><th>Evaluation</th><th>Inference</th><th>Updated</th><th><span class="sr-only">Actions</span></th></tr></thead>
    <tbody>${items.map(m => `<tr class="${sessionRank(m) === 0 ? "model-ready" : ""}">
      <td><button class="table-name" data-action="owned-open" data-id="${esc(m.id)}">${esc(m.name)}</button>
        <small class="model-base">${esc(m.base_model)}${m.source.evidence_kind === "synthetic" ? " · Synthetic data" : ""}</small></td>
      <td data-label="Method">${esc({sft: "SFT · LoRA", dpo: "DPO · LoRA", reward: "Reward model", grpo: "Reward-based RL"}[m.method] || m.method)}</td>
      <td data-label="Evaluation">${modelEvaluation(m)}</td>
      <td data-label="Inference">${modelSessionStatus(m)}</td>
      <td class="muted" data-label="Updated">${esc(date(m.updated_at))}</td>
      <td data-label="Action" class="model-quick-action">${modelSessionAction(m)}</td>
    </tr>`).join("")}</tbody></table></div>`;
}
function modelInventoryStatus() {
  const s = state.modelInventory;
  return (s.sessionError ? '<p class="alert-box">Session updates interrupted. Retrying…</p>' : "") +
    (s.error ? `<p class="alert-box">${esc(s.error)}</p>` : "") +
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
  clearTimeout(modelSessionTimer);
  s.loading = true; s.error = ""; s.sessionError = false; paintModelInventory();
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
    if (current()) { s.loading = false; paintModelInventory(); watchModelSessions(); }
  }
}
// Refresh only active sessions. Preserve the current search, cursor and loaded pages.
function canWatchModels() {
  return state.page === "models" && state.workspace && connected() && !document.hidden &&
    !document.querySelector("dialog[open]");
}
function watchModelSessions() {
  clearTimeout(modelSessionTimer);
  const s = state.modelInventory, epoch = state.epoch, request = s.request;
  const current = () => s === state.modelInventory && epoch === state.epoch &&
    request === s.request && !s.loading && !s.error && canWatchModels();
  const active = s.items.filter(m => m.access.allowed && (m.serving.session_id || m.serving_session));
  if (!active.length || s.watching || !current()) return;
  const m = active[s.sessionIndex % active.length];
  modelSessionTimer = setTimeout(async () => {
    if (!current() || s.watching) return;
    s.watching = true;
    try {
      const item = validateInventoryModel(await api("/v1/trained-models/" + m.id));
      if (!current()) return;
      if (item.id !== m.id) throw Error("Unexpected model");
      const changed = JSON.stringify(item.serving) !== JSON.stringify(m.serving) ||
        item.serving_session !== m.serving_session || item.access.allowed !== m.access.allowed ||
        item.revision !== m.revision;
      if (changed) {
        const focused = $("#model-inventory-table").contains(document.activeElement)
          ? document.activeElement : null;
        s.items = s.items.map(old => old.id === m.id ? item : old);
        paintModelInventory();
        if (focused?.dataset.id) {
          const buttons = $("#model-inventory-table").querySelectorAll("button[data-id]");
          const choices = [...buttons].filter(b => b.dataset.id === focused.dataset.id);
          (choices.find(b => b.dataset.action === focused.dataset.action) || choices[0])?.focus({preventScroll:true});
        }
      }
      if (s.sessionError) {
        s.sessionError = false;
        $("#model-inventory-status").innerHTML = modelInventoryStatus();
      }
    } catch {
      if (current()) {
        s.sessionError = true;
        $("#model-inventory-status").innerHTML = modelInventoryStatus();
      }
    } finally {
      s.watching = false;
      if (s === state.modelInventory) {
        s.sessionIndex++;
        watchModelSessions();
      }
    }
  }, s.sessionError ? 12000 : 4000);
}
document.addEventListener("visibilitychange", watchModelSessions);
document.addEventListener("close", () => queueMicrotask(syncModelInventory), true);
function syncModelInventory() {
  const s = state.modelInventory;
  if (state.page === "models" && state.workspace && connected() && !s.loaded && !s.loading && !s.error)
    refreshModelInventory();
  else watchModelSessions();
}
function searchModelInventory(query) {
  clearTimeout(modelSearchTimer);
  const s = state.modelInventory;
  // Invalidate in-flight reads immediately, before the debounce starts.
  Object.assign(s, {query, items: [], errors: [], next_cursor: null, checked_at: null,
    loaded: false, loading: true, error: "", sessionError: false, request: s.request + 1});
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
  const canServe = canStartModel(m);
  showDetail(m.name, m.base_model,
    `<div class="managed-status">${modelEvaluation(m)}${modelSessionStatus(m)}</div>` +
    `<div class="button-row model-actions">${m.serving_session ? button("View session", "managed-open", `data-id="${esc(m.serving_session)}"`) : canServe ? button("Serve again", "managed-serve", `data-id="${m.id}"`, "primary") : ""}${button("Model files", "managed-files", `data-id="${m.id}" ${m.access.allowed ? "" : "disabled"}`, canServe ? "" : "primary")}${m.serving.available ? button("Try model", "owned-inference", `data-id="${m.id}"`) : ""}${button("View run", "managed-open", `data-id="${m.id}"`)}</div>` +
    (!m.access.allowed ? `<p class="alert-box">${esc(m.access.detail)}</p>` : "") +
    kv([["Method", esc(managedMethods[m.method] || m.method)], ["Data", `${esc(m.source.name)} · ${esc(labelStatus(m.source.evidence_kind))}`],
      ["Training", m.training.steps ? `${esc(m.training.steps)} steps` : "Unrecorded"],
      ["Serving lease", m.serving.available && m.serving.expires_at ? esc(timestamp(m.serving.expires_at * 1000)) : "Not serving"]]) +
    `<div id="managed-run-files"></div><details class="detail-section"><summary>Model identity</summary>${kv([["Run", `<code>${m.id}</code>`], ["Weights SHA-256", `<code>${esc(m.model_sha256)}</code>`], ["Manifest SHA-256", `<code>${esc(m.artifact_sha256)}</code>`]])}<p class="hint">Source approval checked ${esc(timestamp(m.checked_at))}. Model files are verified when opened.</p></details>`);
}
async function modelInventoryAction(action, b) {
  if (action === "owned-batch") return openModelBatch(b.dataset.id);
  if (action === "owned-refresh") return refreshModelInventory();
  if (action === "owned-more") return refreshModelInventory(true);
  if (action === "owned-open") return inspectOwnedModel(b.dataset.id);
  if (action === "owned-inference") {
    const epoch = state.epoch, view = state.selected, page = state.page;
    if (state.inference.pending) throw Error("Finish the current inference request first.");
    const m = validateInventoryModel(await api(`/v1/trained-models/${encodeURIComponent(b.dataset.id)}`));
    if (epoch !== state.epoch || state.page !== page || state.selected !== view || !connected()) return;
    if (sessionRank(m) !== 0) throw Error("This model is not available for inference. Refresh its status.");
    await refreshInference();
    if (epoch !== state.epoch || state.page !== page || state.selected !== view || !connected()) return;
    state.inference.stream = false;
    resetInferenceConversation(m.serving.model);
    navigate("inference");
  }
}
document.addEventListener("input", event => {
  if (event.target.id === "model-search") searchModelInventory(event.target.value);
});
