"use strict";

// Past cloud receipts remain distinct from controller-owned runs and live endpoints.
function newTrainingRecords() { return {items: [], errors: [], next_cursor: null, error: ""}; }
async function readTrainingRecords() {
  try {
    const result = await api("/v1/training-records?limit=100");
    if (!Array.isArray(result?.items) || !Array.isArray(result?.errors)) throw Error();
    return {...result, error: ""};
  } catch {
    return {...state.trainingRecords, error: "Recorded training could not be refreshed. Showing the last saved state."};
  }
}
function recordedTrainingNotice() {
  const records = state.trainingRecords;
  return (records.error ? `<p class="alert-box">${esc(records.error)}</p>` : "") +
    (records.errors.length ? `<p class="alert-box">${records.errors.length} recorded run(s) failed integrity checks.</p>` : "") +
    `<p class="hint">Completed cloud jobs imported with their results. ${records.next_cursor ? "Latest 100 shown. " : ""}Live endpoints are listed in Inference.</p>`;
}
function recordedTrainingTable(items = filtered(state.trainingRecords.items, r => `${r.spec.name} ${r.spec.model} ${r.spec.provider_job_name}`)) {
  if (!items.length) return empty("No recorded cloud runs", "Imported training receipts will appear here.", "", "training");
  return `<div class="table-wrap"><table class="managed-run-table"><thead><tr><th>Run</th><th>Model</th><th>Base → trained</th><th>Training estimate</th><th>Inference</th></tr></thead><tbody>${items.map(r => {
    const s = r.spec, e = s.evaluation;
    return `<tr><td><button class="row-button" data-action="recorded-open" data-id="${esc(r.id)}">${esc(s.name)}</button><small>${esc(date(s.completed_at))} · Recorded</small></td><td data-label="Model">${esc(s.model)}<small>${esc(s.adapter.toUpperCase())} · ${esc(s.method.toUpperCase())} · ${esc(s.optimizer_steps)} steps</small></td><td data-label="Base → trained">${esc(e.baseline_passed)}/${esc(e.total)} → ${esc(e.trained_passed)}/${esc(e.total)}<small>${e.trained_passed < e.baseline_passed ? "Below base model" : "Recorded evaluation"}</small></td><td data-label="Training estimate">${managedMoney(s.training_compute_estimate_usd)}<small>Successful job only</small></td><td data-label="Inference">${badge("Not serving")}</td></tr>`;
  }).join("")}</tbody></table></div>`;
}
function recordedTrainingDetail(r) {
  const s = r.spec, e = s.evaluation;
  const duration = seconds => `${Number(seconds).toLocaleString(undefined, {maximumFractionDigits: 1})} s`;
  const hosting = {not_attempted: "Not attempted", capacity_unavailable: "Cloud capacity unavailable", stopped: "Stopped", failed: "Failed"}[s.hosting_outcome] || "Not verified";
  return `<div class="managed-status">${badge("Training completed", "good")}${badge("Not serving")}${badge(s.evidence_kind)}</div>` +
    `<p>${esc(s.task)}</p><div class="managed-stages"><div><small>Base model</small><strong>${e.baseline_passed} / ${e.total}</strong></div><div><small>After training</small><strong>${e.trained_passed} / ${e.total}</strong></div><div><small>Optimizer steps</small><strong>${s.optimizer_steps}</strong></div><div><small>Training estimate</small><strong>${managedMoney(s.training_compute_estimate_usd)}</strong></div></div>` +
    `<p class="${e.trained_passed < e.baseline_passed ? "alert-box" : "hint"}">${e.trained_passed < e.baseline_passed ? "Quality fell below the base model. " : ""}This record does not approve a release or enable inference.</p>` +
    `<section class="detail-section"><h3>Execution</h3>${kv([["Cloud job", esc(s.provider_job_name)], ["Completed", esc(timestamp(s.completed_at))], ["Compute", esc(`${s.instance_type} · ${s.accelerator}`)], ["Region", esc(s.region)], ["Program time", duration(s.program_seconds)], ["Time including provisioning", duration(s.elapsed_seconds)], ["Billable training time", duration(s.billable_seconds)], ["Hosting", `${esc(hosting)} · ${s.hosting_attempts} attempts`]])}<p class="hint">The estimate covers this successful training job. Failed hosting attempts, storage and shared infrastructure are separate; the invoice is not reconciled.</p></section>` +
    `<section class="detail-section"><h3>Data and weights</h3>${kv([["Train / dev / test", `${s.train_examples} / ${s.dev_examples} / ${s.test_examples}`], ["Model revision", esc(s.model_revision)], ["Model archive", esc(s.artifact_ref)], ["Training data SHA-256", esc(s.training_dataset_sha256)], ["Evaluation SHA-256", esc(e.dataset_sha256)], ["Artifact manifest SHA-256", esc(s.artifact_sha256)]])}<p class="hint">Archive location and hashes are recorded evidence. Storage availability and file contents have not been reverified by this import.</p></section>` +
    `<details class="detail-section"><summary>Provenance</summary>${kv([["Observed", esc(timestamp(s.observed_at))], ["Imported", esc(timestamp(r.imported_at))], ["Imported by", esc(r.imported_by)], ["Data permission", esc(s.data_permission_ref)], ["Price reference", esc(s.price_ref)], ["Source receipt SHA-256", esc(s.source_receipt_sha256)], ["Record digest", esc(r.digest)]])}</details>`;
}
let recordedOpening = 0;
async function recordedTrainingAction(action, b) {
  if (action === "recorded-browse") { state.managed.tab = "recorded"; navigate("training"); return; }
  if (action === "recorded-refresh") {
    const epoch = state.epoch, next = await readTrainingRecords();
    if (epoch !== state.epoch || !connected()) return;
    state.trainingRecords = next;
    render(); return;
  }
  if (action === "recorded-open") {
    const epoch = state.epoch, opening = ++recordedOpening, page = state.page;
    const r = await api(`/v1/training-records/${encodeURIComponent(b.dataset.id)}`);
    if (epoch !== state.epoch || opening !== recordedOpening || page !== state.page || !connected()) return;
    state.selected = {type: "recorded-training", id: r.id};
    showDetail(r.spec.name, `${r.spec.model} · Recorded cloud run`, recordedTrainingDetail(r));
    stopManagedPolling();
  }
}
