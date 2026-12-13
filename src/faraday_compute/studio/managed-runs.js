"use strict";

// Per Datta, Compute build chat, 9 December 2026: data → training → weights →
// inference. River's signed-in run list is a product reference, not a backend.
function newManagedState() {
  return {catalog: null, items: [], tab: "runs", filter: "all", model: "", checkedAt: null, pending: null, error: ""};
}
const managedMethods = {sft: "SFT · examples", dpo: "DPO · preferences",
  reward: "RLHF 1 · Train reward model", grpo: "RLHF 2 · Train policy (GRPO)"};
const managedTerminal = new Set(["stopped", "failed", "evaluation_failed", "artifact_ready"]);
let managedPoll = null, managedOpening = 0;

function managedActive(run) { return !managedTerminal.has(run.phase); }
function managedStatus(run) {
  return run.stop_requested && managedActive(run) ? "Stopping" : ({
    queued: "Queued", staging: run.serving_from ? "Checking weights" : "Preparing data", training: "Training",
    verifying: "Checking weights", candidate: run.progress?.provider_status === "loading_model" ? "Starting GPU" : "Preparing model", evaluating: "Evaluating",
    serving: "Serving", stopped: "Stopped", failed: "Failed",
    evaluation_failed: "Below quality threshold", artifact_ready: "Weights ready",
    attention: "Needs attention", stopping: "Stopping",
  })[run.phase] || labelStatus(run.phase);
}
function managedBadge(run) {
  return badge(managedStatus(run), run.phase === "serving" || run.phase === "artifact_ready" ? "good"
    : ["failed", "evaluation_failed", "attention"].includes(run.phase) ? "bad" : "");
}
function managedMoney(value) { return value == null ? "Unrecorded" : `$${Number(value).toLocaleString(undefined, {maximumFractionDigits: 6})}`; }
function managedCost(rate, seconds, overhead = "0") {
  const micro = value => {
    const [whole, fraction = ""] = String(value).split(".");
    if (!/^\d+$/.test(whole) || !/^\d{0,6}$/.test(fraction)) throw Error("Invalid compute rate");
    return BigInt(whole) * 1000000n + BigInt(fraction.padEnd(6, "0"));
  };
  const amount = (micro(rate) * BigInt(seconds) + 3599n) / 3600n + micro(overhead);
  return `${amount / 1000000n}.${String(amount % 1000000n).padStart(6, "0")}`;
}
function managedPendingHTML() {
  const p = state.managed.pending;
  if (!p) return "";
  return `<section class="method-note"><strong>Check your last submission</strong><p>The response was interrupted. Run ${esc(short(p.id))} may already exist.</p><div class="button-row">${button("Check status", "managed-recover")}${button("Retry same request", "managed-retry", "", "text-button")}</div><small>Retries keep the same run ID and choices.</small></section>`;
}
function managedAvailability() {
  const c = state.managed.catalog;
  if (state.managed.error) return `<div class="alert-box">${esc(state.managed.error)} ${button("Retry", "managed-refresh", "", "text-button")}</div>`;
  if (!c?.available) return `<div class="managed-setup"><span class="setup-status">Compute not connected</span>${button("Set up compute", "page", 'data-id="deployment"', "text-button")}<details><summary>Details</summary><p>${esc(c?.reason || "Managed compute is not configured.")}</p></details></div>`;
  if (c.execution === "local-qualification") return '<p class="managed-local">Local CPU qualification · Synthetic data only · No external compute charge</p>';
  return managedAllowance(c);
}
function managedAllowance(c) {
  const cost = c.compute_allowance, requests = c.inference_allowance;
  if (!cost) return "";
  const active = cost.active_runs >= cost.max_active_runs;
  const compute = cost.history_full ? "Run history full" : managedMoney(cost.available_usd) + " available";
  const inference = !requests ? "Unavailable" : !requests.enabled ? "Paused"
    : Number(requests.remaining_requests).toLocaleString() + (requests.remaining_requests === 1 ? " request left" : " requests left");
  return `<div class="managed-allowance">` +
    `<span>Compute <strong>${esc(compute)}</strong></span>` +
    `<span>Inference <strong>${esc(inference)}</strong></span>` +
    `<span>Active runs <strong>${esc(cost.active_runs)} / ${esc(cost.max_active_runs)}${active ? " · At capacity" : ""}</strong></span>` +
    (c.synthetic_only ? "<span>Synthetic data only</span>" : "") + "</div>";
}
function matchingManagedRuns() {
  return filtered(state.managed.items, r => `${r.request.name} ${r.request.model} ${r.id} ${r.request.recipe.method}`)
    .filter(r => (!state.managed.model || r.request.model === state.managed.model) &&
      (state.managed.filter === "all" || (state.managed.filter === "active") === managedActive(r)));
}
function managedModelFilter() {
  const models = [...new Set([...state.managed.items.map(r => r.request.model), state.managed.model].filter(Boolean))].sort();
  return '<option value="">All base models</option>' + models.map(model => `<option value="${esc(model)}" ${model === state.managed.model ? "selected" : ""}>${esc(model)}</option>`).join("");
}
function managedListSummary() {
  const count = matchingManagedRuns().length, total = state.managed.items.length;
  const activeFilters = state.filter || state.managed.model || state.managed.filter !== "all";
  return `<span>${count} ${count === 1 ? "run" : "runs"}${activeFilters ? ` of ${total}` : ""}${total === 100 ? " · Latest 100 loaded" : ""}</span>` +
    (activeFilters ? button("Clear filters", "managed-clear-filters", "", "text-button") : "");
}
function managedCheckedTime() {
  return state.managed.checkedAt ? `Updated ${new Date(state.managed.checkedAt).toLocaleTimeString(undefined, {hour: "2-digit", minute: "2-digit"})}` : "";
}
function paintManagedList() {
  if (state.managed.tab === "recorded") {
    $("#filtered-table").innerHTML = recordedTrainingTable();
    return;
  }
  if (state.managed.tab === "drafts") {
    $("#filtered-table").innerHTML = trainingDraftTable();
    return;
  }
  $("#filtered-table").innerHTML = managedRunTable();
  $("#managed-runs-count").textContent = state.managed.items.length;
  $("#managed-list-summary").innerHTML = managedListSummary();
  const select = $("#managed-model-filter"), options = managedModelFilter();
  if (select.dataset.options !== options) {
    select.innerHTML = options;
    select.dataset.options = options;
  }
  $("#managed-checked").textContent = managedCheckedTime();
  document.querySelectorAll('[data-action="managed-filter"]').forEach(b => b.setAttribute("aria-pressed", String(b.dataset.value === state.managed.filter)));
}
function managedRunTable(items = matchingManagedRuns()) {
  if (!items.length) return empty(state.managed.items.length ? "No matching runs" : "No training runs yet",
    state.managed.items.length ? "Try a different filter." : state.managed.catalog?.available
      ? "Start a run with a prepared dataset." : "Save a draft now. Connect compute when you're ready to train.",
    "", "training");
  return `<div class="table-wrap"><table class="managed-run-table"><thead><tr><th>Run</th><th>Status</th><th>Base model</th><th>Evaluation</th><th>Created</th></tr></thead><tbody>${items.map(r => {
    const ev = r.progress.evaluation;
    return `<tr><td><button class="row-button" data-action="managed-open" data-id="${esc(r.id)}">${esc(r.request.name)}</button><small class="mono">${esc(short(r.id))}</small></td><td data-label="Status">${managedBadge(r)}</td><td data-label="Base model">${esc(r.request.model)}<small>${esc(r.serving_from ? "Inference session" : managedMethods[r.request.recipe.method] || r.request.recipe.method)}</small></td><td data-label="Evaluation">${ev ? `${esc(ev.passed)} / ${esc(ev.total)} passed` : "—"}</td><td data-label="Created">${esc(date(r.created_at))}</td></tr>`;
  }).join("")}</tbody></table></div>`;
}
function managedCreateButton() {
  const run = state.managed.tab === "runs" && (state.managed.catalog?.available || state.managed.pending);
  return button(`${icon("plus")} ${run ? "New run" : "New draft"}`, run ? "managed-new" : "training-draft-new",
    run && state.managed.pending ? "disabled" : "", "primary");
}
function managedTrainingPage() {
  const drafts = state.managed.tab === "drafts";
  const tabs = `<div class="training-header"><div class="console-tabs" role="group" aria-label="Training views">${button(`Runs <span id="managed-runs-count" class="tab-count">${state.managed.items.length}</span>`, "managed-tab", `data-value="runs" aria-pressed="${state.managed.tab === "runs"}"`, "")}${button(`Recorded <span class="tab-count">${state.trainingRecords?.items.length || 0}</span>`, "managed-tab", `data-value="recorded" aria-pressed="${state.managed.tab === "recorded"}"`, "")}${button(`Drafts <span class="tab-count">${state.trainingDrafts.items.length}</span>`, "managed-tab", `data-value="drafts" aria-pressed="${drafts}"`, "")}</div><div id="managed-create">${managedCreateButton()}</div></div>`;
  const plans = `<details class="detail-section managed-advanced"><summary>Advanced job plans</summary><div class="button-row">${button("New job plan", "new-job-plan", 'data-kind="training"')}</div>${planTable(plansOf("training"))}<details><summary>Training methods</summary>${trainingMethods()}</details></details>`;
  const availability = `<div id="managed-availability">${managedAvailability()}</div>`;
  if (state.managed.tab === "recorded") return tabs + recordedTrainingNotice() + `<div class="run-toolbar">${filterControl("Search recorded runs")}${button(icon("refresh"), "recorded-refresh", 'aria-label="Refresh recorded training"', "text-button")}</div><div class="panel" id="filtered-table">${recordedTrainingTable()}</div>`;
  if (drafts) return tabs + availability + `<div id="managed-pending">${managedPendingHTML()}</div><div class="run-toolbar">${filterControl("Search drafts")}</div><div class="panel" id="filtered-table">${trainingDraftTable()}</div>` + plans;
  return tabs + availability + `<div id="managed-pending">${managedPendingHTML()}</div>` +
    `<div class="run-toolbar"><div class="run-status-filter" role="group" aria-label="Run status">${[["all", "All"], ["active", "Active"], ["inactive", "Finished"]].map(([value, label]) => button(label, "managed-filter", `data-value="${value}" aria-pressed="${state.managed.filter === value}"`, "")).join("")}</div><label class="sr-only" for="managed-model-filter">Filter by base model</label><select id="managed-model-filter">${managedModelFilter()}</select>${filterControl("Search runs")}<div class="run-list-meta"><span id="managed-checked">${esc(managedCheckedTime())}</span>${button(icon("refresh"), "managed-refresh", 'aria-label="Refresh training runs" title="Refresh training runs"', "text-button")}</div></div>` +
    `<div class="panel" id="filtered-table">${managedRunTable()}</div><div class="run-summary" id="managed-list-summary" role="status">${managedListSummary()}</div><p class="hint" id="managed-list-status" role="status"></p>`;
}
function upsertManagedRun(run) {
  if (!run || !/^[a-f0-9]{32}$/.test(run.id) || !Number.isInteger(run.revision) ||
      !run.request || !run.progress || !Array.isArray(run.compute)) throw Error("Run response is incomplete. Check its status again.");
  const previous = state.managed.items.find(r => r.id === run.id);
  if (previous && previous.revision > run.revision) return false;
  state.managed.items = [run, ...state.managed.items.filter(r => r.id !== run.id)]
    .sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 100);
  return true;
}
async function readManagedState() {
  const [catalog, runs] = await Promise.all([api("/v1/managed-runs/catalog"), api("/v1/managed-runs")]);
  if (!Array.isArray(catalog?.models) || !Array.isArray(runs?.items)) throw Error("Training runs could not be loaded.");
  return {catalog, items: runs.items, checkedAt: Date.now(), error: ""};
}
async function refreshManagedRuns() {
  const epoch = state.epoch;
  const next = await readManagedState();
  if (epoch !== state.epoch || !connected()) return;
  Object.assign(state.managed, next);
  if (state.page === "training") render();
}
function sessionDuration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  return s < 60 ? s + "s" : Math.floor(s / 60) + "m " + String(s % 60).padStart(2, "0") + "s";
}
function sessionTiming(r) {
  if (r.stop_requested || !r.serving_from || !["queued", "staging", "candidate", "evaluating", "serving"].includes(r.phase)) return "";
  const now = Date.now(), started = Date.parse(r.created_at);
  const expires = r.progress.lease_expires_at * 1000;
  const current = r.phase === "serving";
  const entries = [];
  if (current && r.progress.endpoint_startup_ms) entries.push(["GPU startup", sessionDuration(r.progress.endpoint_startup_ms / 1000)]);
  if (!current && Number.isFinite(started)) entries.push(["Elapsed", sessionDuration((now - started) / 1000)]);
  if (expires) entries.push(["Time left", sessionDuration((expires - now) / 1000)]);
  const rate = r.compute_estimates?.serving?.hourly_usd;
  if (rate) entries.push(["Serving rate", managedMoney(rate) + "/h"]);
  return entries.map(([k, v]) => `<span>${esc(k)} <b>${esc(v)}</b></span>`).join("");
}
function managedRunMessage(r) {
  if (r.serving_from && r.phase === "staging" && !r.stop_requested) return "Checking saved weights and data permissions.";
  if (r.stop_requested && managedActive(r)) return "Stop requested. Waiting for worker cleanup; compute holds remain until charges are confirmed.";
  if (["training", "candidate"].includes(r.phase) && r.progress.provider_status) {
    const detail = {allocating: "Waiting for GPU capacity.", loading_data: "Loading training data.",
      optimizing: "Training your model.", saving_weights: "Saving model weights.",
      loading_model: "Loading the model for evaluation.", ready: "Model loaded. Evaluation is next."};
    if (detail[r.progress.provider_status]) return detail[r.progress.provider_status];
  }
  return ({queued: "Waiting for a worker.", staging: "Checking permissions and preparing the training partition.",
    training: "Preparing training. Steps appear when the worker reports them.",
    verifying: "Verifying the exported model and adapter.", candidate: "Starting the model privately for evaluation.",
    evaluating: "Testing held-out examples before enabling inference.", serving: "Evaluation passed. Your model is accepting requests.",
    evaluation_failed: "The model missed the quality threshold. Weights are available; inference was not enabled.",
    artifact_ready: "Reward model saved. Choose GRPO with the same dataset and base model to train a policy.",
    stopped: "Workers stopped. Saved weights and results remain available while source permissions allow access.",
    failed: "The run could not finish. Review its activity before starting another run.",
    attention: "An operator needs to reconcile this run. Check its activity or stop it.",
    stopping: "Waiting for worker cleanup.",
  })[r.phase] || "Check the recorded activity.";
}
function managedPerformance(p) {
  const worker = p.evaluation?.worker_metrics;
  const entries = [];
  for (const [label, value] of [
    ["AWS endpoint startup", p.endpoint_startup_ms],
    ["Worker initialization", worker?.runtime_load_ms],
    ["Loading model files", worker?.weights_load_ms],
  ]) {
    if (Number.isSafeInteger(value) && value > 0) entries.push([label, (value / 1000).toFixed(2) + " s"]);
  }
  if (Number.isSafeInteger(worker?.peak_allocated_bytes) && worker.peak_allocated_bytes > 0) {
    entries.push(["Peak PyTorch GPU memory", (worker.peak_allocated_bytes / 2 ** 30).toFixed(2) + " GiB"]);
  }
  if (p.endpoint?.max_concurrency > 1) entries.push(["Concurrent request limit", esc(p.endpoint.max_concurrency)]);
  if (!entries.length) return "";
  return '<section class="managed-evaluation"><h3>Serving performance</h3>' + kv(entries) +
    (p.endpoint_startup_ms && worker?.runtime_load_ms ? '<small>Endpoint startup includes worker initialization and model loading.</small>' : "") +
    '</section>';
}
function managedProgressHTML(r) {
  const p = r.progress, ev = p.evaluation, t = p.training;
  const isServing = r.phase === "serving" && !r.stop_requested;
  const canServe = !r.serving_from && r.phase === "stopped" && ev?.gate_passed &&
    p.artifact?.kind === "causal-lm" && state.managed.catalog?.available && state.managed.catalog.execution === "aws-sagemaker";
  const session = canServe && state.managed.items.find(x => x.serving_from === r.id && managedActive(x));
  const warm = session && session.phase === "serving" && !session.stop_requested && session.progress.lease_expires_at * 1000 > Date.now();
  return `<div class="managed-status">${managedBadge(r)}<span class="hint">${esc(timestamp(r.updated_at))}</span></div><p>${esc(managedRunMessage(r))}</p>` +
    (r.serving_from && !r.stop_requested && managedActive(r) ? `<div class="session-timing" id="session-timing">${sessionTiming(r)}</div>` : "") +
    (p.reason ? `<p class="alert-box">${esc(p.reason)}</p>` : "") +
    `<div class="managed-stages">${[["Training", r.serving_from ? "Reused" : t ? `${t.steps} steps` : Number.isInteger(p.training_metrics?.steps) ? `${p.training_metrics.steps} steps reported` : "Awaiting result", !!t || !!r.serving_from], ["Weights", p.artifact ? "Verified" : r.serving_from ? "Checking" : "Awaiting export", !!p.artifact], ["Evaluation", ev ? `${ev.passed} / ${ev.total} passed` : r.request.recipe.method === "reward" ? "Not a chat model" : "Awaiting result", !!ev?.gate_passed], ["Inference", isServing || warm ? "Serving" : "Not serving", isServing || warm]].map(([label, value, done]) => `<div class="${done ? "complete" : ""}"><small>${label}</small><strong>${esc(value)}</strong></div>`).join("")}</div>` +
    `<div class="button-row">${warm ? button("Try model", "managed-inference", `data-id="${esc(session.id)}"`, "primary") : ""}${session ? button("View session", "managed-open", `data-id="${esc(session.id)}"`, warm ? "" : "primary") : canServe ? button("Serve again", "managed-serve", `data-id="${r.id}"`, "primary") : ""}${isServing ? button("Try model", "managed-inference", `data-id="${r.id}"`, "primary") : ""}${p.artifact ? button("Model files", "managed-files", `data-id="${r.id}"`) : ""}${button("Activity", "managed-events", `data-id="${r.id}"`)}${managedActive(r) ? button(r.stop_requested ? "Stopping…" : "Stop run", "managed-stop", `data-id="${r.id}" ${r.stop_requested ? "disabled" : ""}`, "text-button") : ""}</div>` +
    (ev ? `<section class="managed-evaluation"><h3>Evaluation</h3>${kv([["Score", `${(ev.score * 100).toFixed(1)}%`], ["Required", `${(ev.min_score * 100).toFixed(1)}%`], ["Metric", esc(labelStatus(ev.metric))], ["Cases / errors", `${esc(ev.total)} / ${esc(ev.errors)}`], ...(ev.batch_size ? [["Evaluation batches", `${esc(ev.batches)} · up to ${esc(ev.batch_size)} cases each`], ["Evaluation time", `${(Number(ev.evaluation_elapsed_ms) / 1000).toFixed(2)} s`]] : [])])}</section>` : "") +
    managedPerformance(p) +
    (t ? `<p class="hint">${esc(t.steps)} optimizer steps · Loss ${Number(t.training_loss).toPrecision(4)}${t.learning_kind ? ` · ${esc(labelStatus(t.learning_kind))}` : ""}</p>` : "") +
    (isServing && p.lease_expires_at ? `<p class="hint">Serving ends ${esc(timestamp(p.lease_expires_at * 1000))}. Request allowance: ${esc(r.request.serving_requests)}.</p>` : "");
}
function managedComputeHTML(run) {
  const estimates = Object.entries(run.compute_estimates || {}).map(([stage, usage]) => {
    const total = usage.estimated_usd == null ? "" : ` · ${managedMoney(usage.estimated_usd)} est.`;
    return `<p class="hint">${esc(labelStatus(stage))} · ${esc(usage.instance)} · ${managedMoney(usage.hourly_usd)}/h${total}</p>`;
  }).join("");
  const basis = estimates ? '<small>Training uses billable seconds. Serving includes startup through cleanup.</small>' : "";
  return estimates + basis + `<div class="table-wrap"><table><thead><tr><th>Compute</th><th>Allowance</th><th>Held</th><th>Recorded charge</th></tr></thead><tbody>${run.compute.map(c => `<tr><td>${esc(labelStatus(c.stage))}</td><td>${managedMoney(c.reserved_usd)}</td><td>${managedMoney(c.held_usd)}</td><td>${managedMoney(c.recorded_charge_usd)}</td></tr>`).join("")}</tbody></table></div><p class="hint">Compute only. Storage and shared infrastructure are separate. Holds remain until charges are confirmed.</p>`;
}
async function inspectManagedRun(id) {
  const epoch = state.epoch, opening = ++managedOpening;
  const r = await api(`/v1/managed-runs/${encodeURIComponent(id)}`);
  if (epoch !== state.epoch || opening !== managedOpening || !connected()) return;
  upsertManagedRun(r);
  state.selected = {type: "managed-run", id: r.id, record: r};
  showDetail(r.request.name, `${r.request.model} · ${r.serving_from ? "Inference session" : managedMethods[r.request.recipe.method] || r.request.recipe.method}`,
    (r.serving_from ? button("View training run", "managed-open", `data-id="${esc(r.serving_from)}"`, "text-button") : "") +
    (r.learning_draft ? `<div class="managed-draft-link">${button("From draft: " + esc(r.learning_draft.name), "training-draft-open", `data-id="${esc(r.learning_draft.id)}"`, "text-button")}<span>Revision ${esc(r.learning_draft.revision)}</span></div>` : "") +
    `<div id="managed-run-progress">${managedProgressHTML(r)}</div><section id="managed-metrics" class="detail-section"></section><p id="managed-live-status" class="hint" role="status"></p><div id="managed-run-files"></div><div id="managed-run-events"></div><details class="detail-section"><summary>Compute and request details</summary><div id="managed-run-compute">${managedComputeHTML(r)}</div>${rawDetails(r.request, "Run configuration")}<p class="mono">${esc(r.id)}</p></details>`);
  syncManagedPolling();
  if (!r.serving_from) await beginManagedMetrics(r);
}
function stopManagedPolling() {
  if (managedPoll) clearTimeout(managedPoll.timer);
  managedPoll = null;
}
function managedViewCurrent(view) {
  return managedPoll === view && view.epoch === state.epoch && connected() && !document.hidden &&
    (view.id ? $("#detail-dialog").open && state.selected?.type === "managed-run" && state.selected.id === view.id
      : state.page === "training" && state.managed.tab === "runs" && !document.querySelector("dialog[open]"));
}
function syncManagedPolling() {
  stopManagedPolling();
  if (!connected() || !state.workspace || document.hidden || $("#action-dialog").open) return;
  const selected = $("#detail-dialog").open && state.selected?.type === "managed-run" ? state.selected : null;
  if (!selected && (state.page !== "training" || state.managed.tab !== "runs" || document.querySelector("dialog[open]"))) return;
  const view = {id: selected?.id, epoch: state.epoch, pending: false};
  managedPoll = view;
  view.timer = setTimeout(() => pollManagedRuns(view), 2500);
}
async function pollManagedRuns(view) {
  if (!managedViewCurrent(view) || view.pending) return;
  view.pending = true;
  try {
    if (view.id) {
      const run = await api(`/v1/managed-runs/${view.id}`);
      if (!managedViewCurrent(view)) return;
      if (run.revision >= state.selected.record.revision && upsertManagedRun(run)) {
        const changed = run.revision !== state.selected.record.revision;
        state.selected.record = run;
        if (!changed && run.serving_from && managedActive(run)) {
          const timing = $("#session-timing");
          if (timing) timing.innerHTML = sessionTiming(run);
        }
        // Leave file links, activity, expanded details, focus and dialog scroll alone.
        if (changed) {
          $("#managed-run-progress").innerHTML = managedProgressHTML(run);
          $("#managed-run-compute").innerHTML = managedComputeHTML(run);
        }
      }
      if (!run.serving_from) await refreshManagedMetrics(run);
    } else {
      const next = await readManagedState();
      if (!managedViewCurrent(view)) return;
      const changed = JSON.stringify(state.managed.items) !== JSON.stringify(next.items);
      const catalogChanged = JSON.stringify(state.managed.catalog) !== JSON.stringify(next.catalog) || state.managed.error;
      Object.assign(state.managed, next);
      if (changed) paintManagedList();
      $("#managed-checked").textContent = managedCheckedTime();
      if (catalogChanged) {
        $("#managed-availability").innerHTML = managedAvailability();
        $("#managed-create").innerHTML = managedCreateButton();
        if (!changed) paintManagedList();
      }
    }
    const status = $(view.id ? "#managed-live-status" : "#managed-list-status");
    if (status) status.textContent = "";
  } catch {
    if (managedViewCurrent(view)) {
      const status = $(view.id ? "#managed-live-status" : "#managed-list-status");
      if (status) status.textContent = "Updates interrupted. Showing the last saved state; retrying shortly.";
    }
  } finally {
    view.pending = false;
    if (managedViewCurrent(view)) view.timer = setTimeout(() => pollManagedRuns(view), 3000);
  }
}
async function submitManagedRun(body, retry = false, path = "/v1/managed-runs") {
  const epoch = state.epoch;
  const pending = retry ? state.managed.pending : {id: body.id, body: JSON.stringify(body), path, epoch};
  if (!pending || pending.epoch !== epoch || (state.managed.pending && !retry)) throw Error("Check the previous submission first.");
  state.managed.pending = pending;
  try {
    const run = await api(pending.path, {method: "POST", body: pending.body});
    if (epoch !== state.epoch || !connected()) return null;
    if (run?.id !== pending.id.replaceAll("-", "").toLowerCase()) throw Error("Run identity was not confirmed.");
    upsertManagedRun(run);
    state.managed.pending = null;
    return run;
  } catch (error) {
    if (epoch !== state.epoch) return null;
    // A rejected first submission can be edited. An uncertain attempt retains
    // its exact serialized body even when a subsequent retry is rejected.
    if (!retry && error.status >= 400 && error.status < 500 && error.status !== 408) {
      state.managed.pending = null;
      throw error;
    }
    return null;
  }
}
async function recoverManagedRun() {
  const pending = state.managed.pending, epoch = state.epoch;
  if (!pending || pending.epoch !== epoch) return;
  let run;
  try { run = await api(`/v1/managed-runs/${pending.id}`); }
  catch (error) {
    if (epoch !== state.epoch) return;
    throw Error(error.status === 404 ? "No run is recorded yet. Retry the same request to keep its ID and avoid a duplicate." : "Could not confirm this run. Keep its ID and check again.");
  }
  if (epoch !== state.epoch || state.managed.pending !== pending) return;
  if (run?.id !== pending.id.replaceAll("-", "").toLowerCase()) throw Error("Run identity was not confirmed.");
  upsertManagedRun(run);
  state.managed.pending = null;
  render();
  await inspectManagedRun(run.id);
}
async function managedFiles(id) {
  const epoch = state.epoch, view = state.selected;
  const manifest = await api(`/v1/managed-runs/${id}/artifact`);
  if (epoch !== state.epoch || state.selected !== view || !["managed-run", "trained-model"].includes(view?.type) || view.id !== id || !$("#detail-dialog").open) return;
  state.selected.manifest = manifest;
  const groups = [["Merged model", "merged", "model"], ["LoRA adapter", "adapter", "adapter"]];
  $("#managed-run-files").innerHTML = `<section class="detail-section"><h3>Model files</h3><p class="hint">Weights for inference or a new training run. Optimizer state is not included.</p>${groups.map(([label, prefix, key]) => `<h4>${label}</h4><div class="table-wrap"><table><thead><tr><th>File</th><th>Size</th><th></th></tr></thead><tbody>${Object.entries(manifest[key].files).map(([name, info]) => `<tr><td class="mono">${esc(name)}</td><td>${(info.bytes / 1048576).toFixed(2)} MB</td><td>${button(info.bytes > 32 * 1048576 ? "Download command" : "Download", "managed-download", `data-id="${id}" data-file="${esc(prefix + "/" + name)}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`).join("")}${button("Download manifest", "managed-manifest", `data-id="${id}"`, "text-button")}<div id="managed-download-command"></div></section>`;
}
async function managedDownload(id, file) {
  const view = state.selected, epoch = state.epoch;
  if (!["managed-run", "trained-model"].includes(view?.type) || view.id !== id || !view.manifest) return;
  const [prefix, ...parts] = file.split("/"), key = {merged: "model", adapter: "adapter"}[prefix];
  const info = key && view.manifest[key]?.files[parts.join("/")];
  if (!info) throw Error("File is not in the verified model manifest.");
  const path = `/v1/managed-runs/${id}/files/${file.split("/").map(encodeURIComponent).join("/")}`;
  if (info.bytes > 32 * 1048576) {
    const command = `curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" "$FARADAY_URL${path}" --output model-file\n# SHA-256: ${info.sha256}`;
    $("#managed-download-command").innerHTML = `<p class="hint">Download large weights directly to disk using your configured API access.</p><pre class="code">${esc(command)}</pre>`;
    return;
  }
  const blob = await api(path, {blob: true, timeoutMs: 120000});
  if (epoch !== state.epoch || state.selected !== view) return;
  const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()))].map(n => n.toString(16).padStart(2, "0")).join("");
  if (epoch !== state.epoch || state.selected !== view) return;
  if (blob.size !== info.bytes || digest !== info.sha256) throw Error("Downloaded file failed verification. Nothing was saved.");
  saveBlob(blob, parts.at(-1));
}

document.addEventListener("visibilitychange", syncManagedPolling);
document.addEventListener("change", event => {
  if (event.target.id !== "managed-model-filter" || state.page !== "training") return;
  state.managed.model = event.target.value;
  paintManagedList();
});
document.querySelectorAll("dialog").forEach(dialog => dialog.addEventListener("close", () => {
  // Other close handlers may clear the active detail first.
  queueMicrotask(syncManagedPolling);
}));
async function managedRunAction(action, b) {
  if (action === "managed-tab") {
    if (!["runs", "drafts", "recorded"].includes(b.dataset.value)) return;
    state.managed.tab = b.dataset.value;
    state.filter = "";
    render();
    $(`[data-action="managed-tab"][data-value="${state.managed.tab}"]`).focus({preventScroll: true});
    return;
  }
  if (action === "managed-new") return openManagedRun();
  if (action === "managed-refresh") return refreshManagedRuns();
  if (action === "managed-filter") { state.managed.filter = b.dataset.value; paintManagedList(); return; }
  if (action === "managed-clear-filters") {
    state.managed.filter = "all"; state.managed.model = ""; state.filter = "";
    $("#table-filter").value = "";
    paintManagedList(); return;
  }
  if (action === "managed-metrics-download") return downloadManagedMetrics(b.dataset.id);
  if (action === "managed-serve") return openSavedServing(b.dataset.id);
  if (action === "managed-open") return inspectManagedRun(b.dataset.id);
  if (action === "managed-recover") return recoverManagedRun();
  if (action === "managed-retry") {
    const run = await submitManagedRun(null, true);
    if (!connected()) return;
    render();
    if (run) await inspectManagedRun(run.id);
    else notify("The outcome is still unconfirmed. Check status before starting another run.", true);
    return;
  }
  const id = b.dataset.id, epoch = state.epoch;
  if (action === "managed-stop") {
    const run = await post(`/v1/managed-runs/${id}/stop`);
    if (epoch !== state.epoch || !connected()) return;
    upsertManagedRun(run);
    if (state.selected?.type === "managed-run" && state.selected.id === id) {
      state.selected.record = run;
      $("#managed-run-progress").innerHTML = managedProgressHTML(run);
    }
    return;
  }
  if (action === "managed-files") return managedFiles(id);
  if (action === "managed-download") return managedDownload(id, b.dataset.file);
  if (action === "managed-manifest") {
    const manifest = await api(`/v1/managed-runs/${id}/artifact`);
    if (epoch !== state.epoch || !["managed-run", "trained-model"].includes(state.selected?.type) || state.selected.id !== id) return;
    return saveBlob(new Blob([json(manifest)], {type: "application/json"}), `${id}-manifest.json`);
  }
  if (action === "managed-events") {
    const events = await api(`/v1/managed-runs/${id}/events`);
    if (epoch !== state.epoch || state.selected?.type !== "managed-run" || state.selected.id !== id || !$("#detail-dialog").open) return;
    $("#managed-run-events").innerHTML = `<section class="detail-section"><h3>Recorded activity</h3><ol class="managed-events">${events.filter(e => e.actor !== "training-metrics").slice(-30).reverse().map(e => `<li><strong>${esc(labelStatus(e.detail?.phase || e.action))}</strong><small>${esc(timestamp(e.at))}</small></li>`).join("")}</ol></section>`;
  }
  if (action === "managed-inference") {
    // Use the same current source, lease and budget checks as the Models page.
    return modelInventoryAction("owned-inference", b);
  }
}
