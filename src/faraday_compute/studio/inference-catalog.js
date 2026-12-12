"use strict";

// Per Datta, Compute build chat, 10 December 2026: use River's signed-in
// console as a layout reference, with Faraday's actual endpoints and controls.
let inferenceCatalogOpening = 0;
function inferenceNavigation() {
  const view = state.inference.view;
  return heading("Inference", "", `<details class="console-menu"><summary>Manage</summary><div>${button("Model names", "inference-alias-list")}${button("Budgets", "inference-budgets")}${button("Application access", "inference-access-list")}${button("Saved setups", "inference-saved-list")}</div></details>` + button(`${icon("plus")} Add endpoint`, "inference-setup", "", "primary")) +
    `<nav class="console-tabs" aria-label="Inference views">${[["models", "Models"], ["playground", "Playground"]].map(([value, label]) => button(label, "inference-view", `data-view="${value}" aria-pressed="${view === value}"`, "")).join("")}</nav>`;
}
function inferenceCatalogEntries() {
  return [
    ...(state.inferenceAliases?.items || []).map(alias => ({name: alias.name, alias,
      endpoint: alias.target || state.endpoints.find(e => e.config.name === alias.endpoint)})),
    ...state.endpoints.map(endpoint => ({name: endpoint.config.name, endpoint})),
  ];
}
function inferenceCatalogState(entry) {
  const e = entry.endpoint;
  if (entry.alias && !entry.alias.enabled || e && !e.enabled) return "Paused";
  if (entry.alias?.blocker || !e ||
      !e.budget?.enabled || !e.budget.can_dispatch || !e.requests_remaining) return "Needs attention";
  if (e.credential_configured === false)
    return !entry.alias && inferenceKeyProvider(e) ? "Use your key" : "Needs attention";
  return "Configured"; // Configuration is not a live provider health check.
}
function inferenceCatalogCards() {
  const query = state.inference.catalogQuery.trim().toLowerCase();
  const entries = inferenceCatalogEntries().filter(e =>
    `${e.name} ${e.endpoint?.config.model || ""} ${e.endpoint?.config.provider || ""}`.toLowerCase().includes(query));
  if (!entries.length) return empty(query ? "No matching models" : "Connect your first model",
    query ? "Try another name or base model." : "Add an existing endpoint or train a model.", query ? button("Clear search", "inference-catalog-clear") :
      button("Add endpoint", "inference-setup", "", "primary") + button("View training", "page", 'data-id="training"'), "inference");
  return `<div class="inference-catalog-grid">${entries.map(entry => {
    const e = entry.endpoint, c = e?.config, status = inferenceCatalogState(entry);
    const price = value => value == null ? "Not set" : budgetMoney(value);
    const attrs = `data-name="${esc(entry.name)}" ${state.inference.pending ? "disabled" : ""}`;
    return `<article class="inference-model-card"><div class="catalog-card-heading"><h2>${esc(entry.name)}</h2>${badge(status, status === "Configured" ? "" : "warn")}</div><p class="catalog-model">${esc(c?.model || entry.alias?.endpoint || "Target unavailable")}</p><div class="catalog-tags"><span>${entry.alias ? `Model name · v${entry.alias.revision}` : esc(c?.provider === "bedrock" ? "Amazon Bedrock" : c?.provider || "Endpoint")}</span><span>${!c ? "Capture settings unavailable" : c.trace?.consent ? "Content capture on" : "Metadata only"}</span></div><dl class="catalog-prices"><div><dt>Input / 1M</dt><dd>${price(c?.pricing?.input_usd_per_million)}</dd></div><div><dt>Output / 1M</dt><dd>${price(c?.pricing?.output_usd_per_million)}</dd></div><div><dt>Hold / request</dt><dd>${price(e?.budget?.config.reserve_per_request_usd)}</dd></div></dl><div class="catalog-allowance"><span>${e ? `${esc(e.requests_remaining)} ${e.requests_remaining === 1 ? "request" : "requests"} left` : "Target unavailable"}</span>${entry.alias ? button("Manage name", "inference-alias-open", `data-name="${esc(entry.name)}"`, "text-button") : ""}</div><div class="catalog-card-actions">${button(`${icon("inference")} Try model`, "inference-catalog-chat", attrs, "primary")}${button(`${icon("code")} Use API`, "inference-catalog-code", attrs)}${c ? button("Benchmark", "env-model-benchmark", `data-model="${esc(c.name)}" ${state.inference.pending ? "disabled" : ""}`, "text-button") : ""}</div></article>`;
  }).join("")}</div>`;
}
function inferenceCatalogPage() {
  return `<div class="catalog-toolbar"><label class="sr-only" for="inference-catalog-search">Search models</label><input id="inference-catalog-search" type="search" class="filter-input" placeholder="Search models" value="${esc(state.inference.catalogQuery)}" maxlength="120" />${button(`${icon("refresh")} Refresh`, "inference-refresh")}</div>` +
    (state.inferenceAliases?.errors?.length ? '<p class="alert-box">Some model names could not be verified. Open Manage → Model names to review them.</p>' : "") +
    `<div id="inference-catalog-results">${inferenceCatalogCards()}</div>` +
    (inferenceCatalogEntries().length ? '<p class="catalog-footnote">Operator-set token estimates. Holds are not charges. Availability is checked when you send.</p>' : "") +
    (state.endpoints.length === 200 || state.inferenceAliases?.next_cursor ? '<p class="hint">Showing the first 200 endpoints and model names. Use Manage → Model names to find more names.</p>' : "");
}
async function inferenceCatalogAction(action, element) {
  const chat = state.inference, epoch = state.epoch, opening = ++inferenceCatalogOpening;
  if (action === "inference-view") {
    if (!["models", "playground"].includes(element.dataset.view)) return;
    chat.view = element.dataset.view; render(); return;
  }
  if (action === "inference-catalog-clear") {
    chat.catalogQuery = ""; render(); $("#inference-catalog-search")?.focus(); return;
  }
  if (chat.pending) throw Error("Finish the current request before changing models.");
  const name = element.dataset.name;
  await refreshInference();
  if (epoch !== state.epoch || opening !== inferenceCatalogOpening || state.page !== "inference" || !connected() || chat !== state.inference) return;
  if (!inferenceCatalogEntries().some(e => e.name === name)) throw Error("This model is no longer listed. Refresh the models.");
  const previousView = chat.view;
  if (chat.model !== name) {
    // Non-streaming works for both managed workers and external endpoints.
    // Users can opt into streaming once they know their target supports it.
    chat.stream = false;
    resetInferenceConversation(name);
  }
  if (action === "inference-catalog-code") {
    chat.view = previousView; render(); inferenceCode(); return;
  }
  chat.view = "playground"; render();
  // A connection check sends no prompt and reserves no budget. Keep it out of
  // catalog browsing and API examples; only check when the user tries a model.
  if (inferenceEndpoint()?.config.aws) await inferenceAction("inference-aws-check", element);
  if (epoch === state.epoch && opening === inferenceCatalogOpening &&
      state.page === "inference" && connected() && chat === state.inference)
    $("#inference-prompt")?.focus();
}
document.addEventListener("input", event => {
  if (event.target.id !== "inference-catalog-search") return;
  state.inference.catalogQuery = event.target.value;
  $("#inference-catalog-results").innerHTML = inferenceCatalogCards();
});
