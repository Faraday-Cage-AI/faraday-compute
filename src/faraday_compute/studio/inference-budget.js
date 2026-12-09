"use strict";

function budgetMoney(value) {
  if (value == null) return "Unknown";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: 6,
  }).format(Number(value));
}
function inferenceBudgetCard(endpoint, review = true) {
  if (!endpoint) return "";
  const b = endpoint.budget;
  if (!b)
    return `<section class="panel budget-empty"><div><strong>Set a budget before your first request</strong><p>Choose a shared allowance. Every call holds money until you reconcile its charge.</p></div>${button("Set up budget", "inference-budgets", "", "primary")}</section>`;
  return `<section class="panel budget-card" aria-label="Inference budget"><div class="budget-title"><div><span class="eyebrow">${esc(b.config.project)} · ${esc(b.config.name)}</span><h3>Inference budget ${badge(b.enabled ? (b.can_dispatch ? "Available" : "At limit") : "Paused", b.can_dispatch ? "good" : "warn")}</h3></div>${review ? button("Review budget", "inference-budget-detail", `data-name="${esc(b.config.name)}"`, "text-button") : ""}</div><div class="budget-amounts"><div><span>Available</span><strong>${budgetMoney(b.available_usd)}</strong><small>of ${budgetMoney(b.config.max_usd)} lifetime allowance</small></div><div><span>Held for requests</span><strong>${budgetMoney(b.held_usd)}</strong><small>Released only when charges are reconciled</small></div><div><span>Recorded charges</span><strong>${budgetMoney(b.recorded_charges_usd)}</strong><small>Recorded by your operator</small></div></div><div class="budget-foot"><span>${budgetMoney(b.config.reserve_per_request_usd)} held per request · ${b.pending}/${b.config.max_concurrency} in flight across endpoints</span>${Number(b.over_limit_usd) > 0 ? `<strong class="budget-warning">${budgetMoney(b.over_limit_usd)} over allowance</strong>` : ""}</div></section>`;
}

async function showInferenceBudgets() {
  const budgets = await api("/v1/inference/budgets"),
    endpoint = inferenceEndpoint();
  showDetail(
    "Inference budgets",
    "Shared across endpoints",
    `<p>Choose how much this installation may reserve. Holds and recorded charges count against the allowance. This does not cap your AWS bill.</p><div class="button-row">${button("Create budget", "inference-budget-create", "", "primary")}</div>${budgets.length ? `<div class="budget-list">${budgets.map((b) => `<article class="budget-list-item"><div><strong>${esc(b.config.name)}</strong><p>${esc(b.config.project)} · ${budgetMoney(b.available_usd)} available of ${budgetMoney(b.config.max_usd)}</p>${badge(b.enabled ? "Active" : "Paused")}</div><div class="button-row">${button("Review", "inference-budget-detail", `data-name="${esc(b.config.name)}"`)}${endpoint && !endpoint.budget ? button("Attach", "inference-budget-attach", `data-name="${esc(b.config.name)}" data-endpoint="${esc(endpoint.config.name)}"`, "primary") : ""}</div></article>`).join("")}</div>` : `<p>No budgets yet. Create one, then attach it to an endpoint.</p>`}`,
  );
}

function createInferenceBudget() {
  $("#detail-dialog").close();
  openForm(
    "Create an inference budget",
    "A local lifetime allowance, shared by the endpoints you attach. No money is transferred and no cloud resources are created.",
    [
      slugField("name", "Budget name", "pilot-inference"),
      slugField("project", "Project", "pilot"),
      {
        name: "max_usd",
        label: "Total allowance (USD)",
        required: true,
        value: "10.00",
        pattern: "[0-9]+(\\.[0-9]{1,6})?",
        maxLength: 20,
        hint: "Holds plus recorded charges must fit before a new request starts. The allowance cannot be edited or reset.",
      },
      {
        name: "reserve_per_request_usd",
        label: "Hold per request (USD)",
        required: true,
        value: "0.10",
        pattern: "[0-9]+(\\.[0-9]{1,6})?",
        maxLength: 20,
        hint: "Choose a conservative amount covering the endpoint’s maximum input, output and provider charges. This is your reserve, not a price estimate.",
      },
      {
        name: "max_concurrency",
        label: "Requests in flight",
        type: "number",
        min: 1,
        max: 128,
        value: 4,
        required: true,
        hint: "Shared across all endpoints using this budget.",
      },
      {
        name: "approval_ref",
        label: "Budget review reference",
        required: true,
        maxLength: 500,
        placeholder: "Internal approval or ticket",
        hint: "A reference only. Do not enter credentials, payment details or raw bills.",
      },
    ],
    "Create budget",
    async (v) => {
      const b = await post("/v1/inference/budgets", v);
      await refreshInference();
      render();
      await showInferenceBudget(b.config.name);
    },
  );
}

function comparisonReturn(runId) {
  return runId ? button("Back to comparison", "env-report", `data-id="${esc(runId)}"`) : "";
}

async function showInferenceBudget(name, after = 0, runId = "") {
  const [b, events, holds] = await Promise.all([
    api(`/v1/inference/budgets/${name}`),
    api(`/v1/inference/budgets/${name}/events`),
    api(`/v1/inference/budgets/${name}/holds?after=${after}`),
  ]);
  const endpoint = inferenceEndpoint();
  showDetail(
    b.config.name,
    "Inference budget",
    `${comparisonReturn(runId)}${inferenceBudgetCard({ budget: b }, false)}<p>Calls that fail, time out or return no usage keep their hold. Token estimates do not release funds. Pause stops new requests; reserved calls may finish.</p><div class="button-row">${button(b.enabled ? "Pause budget" : "Resume budget", "inference-budget-state", `data-name="${esc(name)}" data-enabled="${!b.enabled}" data-run-id="${esc(runId)}"`)}${endpoint && !endpoint.budget ? button(`Attach to ${endpoint.config.name}`, "inference-budget-attach", `data-name="${esc(name)}" data-endpoint="${esc(endpoint.config.name)}"`, "primary") : ""}</div>${b.review_required ? `<p class="budget-warning">${b.review_required} request(s) exceeded their reserve. Reconcile their charges before resuming.</p>` : ""}<p class="hint">Approval: ${esc(b.config.approval_ref)}. This ledger covers requests made through this installation after attachment. Earlier requests and other cloud costs are excluded. Recorded charges are entered by your operator and are not verified against AWS invoices.</p>${inferenceBudgetHolds(name, holds, after, runId)}<details><summary>Audit trail · first ${events.length} events</summary><pre class="code">${esc(json(events))}</pre><p class="hint">Read additional events with the API or CLI using the last sequence number.</p></details>`,
  );
}

async function attachInferenceBudget(name, endpoint) {
  const b = await api(`/v1/inference/budgets/${name}`);
  $("#detail-dialog").close();
  openForm(
    "Attach budget",
    `Attach ${endpoint} to ${name}: ${budgetMoney(b.available_usd)} available, ${budgetMoney(b.config.reserve_per_request_usd)} held per request. This cannot be changed later. Previous requests are not included.`,
    [
      confirmation(
        "I reviewed the allowance and per-request hold for this endpoint.",
      ),
    ],
    "Attach budget",
    async () => {
      await post(`/v1/inference/endpoints/${endpoint}/budget`, {
        budget: name,
      });
      await refreshInference();
      render();
      notify("Budget attached. No request has been sent.");
    },
  );
}

function changeInferenceBudget(name, enabled, runId = "") {
  $("#detail-dialog").close();
  openForm(
    enabled ? "Resume budget" : "Pause budget",
    "Existing holds and charges stay in place. Reserved requests may still finish and incur charges.",
    [
      {
        name: "reason",
        label: "Review reference or reason",
        required: true,
        maxLength: 500,
      },
    ],
    enabled ? "Resume budget" : "Pause budget",
    async (v) => {
      await post(`/v1/inference/budgets/${name}/state`, { ...v, enabled });
      await refreshInference();
      render();
      await showInferenceBudget(name, 0, runId);
    },
  );
}

function inferenceChargeDetails(record, runId = "") {
  const b = record.budget;
  const attrs = `data-id="${esc(record.id)}" data-run-id="${esc(runId)}"`;
  const review = record.unknown_review;
  const history = review ? `<h3>Outcome review</h3>${kv([
    ["Marked unknown by", esc(review.actor)],
    ["Recorded", esc(timestamp(review.at))],
    ["Evidence reference", esc(review.evidence_ref)],
  ])}<p class="hint">The operator confirmed the original runner stopped. Provider outcome and charges remain unverified.</p>` : "";
  const funds = b ? `<h3>Charge review</h3>${kv([
    ["Budget", esc(b.name)],
    ["Held", budgetMoney(b.held_usd)],
    ["Recorded charge", budgetMoney(b.recorded_charge_usd)],
    ["Token estimate", budgetMoney(b.estimated_usd)],
  ])}` : '<p class="hint">This request predates budget accounting.</p>';
  if (record.status === "pending")
    return `${funds}<p>Pending requests cannot be reconciled. Review whether the original runner has stopped first. The money hold will remain.</p>${button("Review unresolved request", "inference-unknown-review", attrs)}`;
  return `${history}${funds}${b ? button(b.recorded_charge_usd == null ? "Reconcile charge" : "Correct recorded charge", "inference-charge", attrs) + '<p class="hint">Use provider billing evidence or an internal reconciliation record. Estimates alone do not establish a charge.</p>' : ""}`;
}

let inferenceRecoveryView = null;
function stopInferenceRecovery() { inferenceRecoveryView = null; }

async function reviewUnknownInference(id, runId = "") {
  const view = {id, runId, epoch: state.epoch};
  inferenceRecoveryView = view;
  const preview = await api(`/v1/inference/requests/${id}/recovery`);
  if (inferenceRecoveryView !== view || state.epoch !== view.epoch || !connected()) return;
  const record = preview.request;
  const explanation = {
    active: "The local runner is still active. Wait for it to finish, then refresh. Recovery is disabled while it owns this request.",
    inactive: "No local runner holds this request. Confirm that the original process has stopped before marking its outcome unknown. The provider may still have processed or billed it.",
    untracked: "This request has no usable runner tracking. Check the original process yourself before continuing. A missing lock is not proof that the request stopped.",
    unavailable: "Runner tracking could not be checked. Ask the operator to restore access, then refresh. No outcome or funds have changed.",
    not_pending: "This request already has a recorded outcome. Review its current evidence below.",
  }[preview.runner_state] || "Runner status is unavailable. Refresh before continuing.";
  showDetail("Review unresolved request", "Request recovery", `${comparisonReturn(runId)}<div class="button-row">${badge(record.status)}${button("Refresh check", "inference-unknown-review", `data-id="${esc(id)}" data-run-id="${esc(runId)}"`, "text-button")}</div><p class="method-note">${esc(explanation)}</p>${kv([
    ["Endpoint", esc(record.endpoint)],
    ["Request", `<span class="mono">${esc(record.id)}</span>`],
    ["Started", esc(timestamp(record.started_at))],
    ["Held", record.budget ? budgetMoney(record.budget.held_usd) : "No accounting record"],
    ["Checked", esc(timestamp(preview.checked_at))],
  ])}${preview.can_acknowledge ? `<h3>Keep the outcome honest</h3><p>Marking this request unknown releases its local concurrency slot. Its request allowance stays used and its money stays held. This does not cancel provider work, recover an answer or send another request.</p>${button("Mark outcome unknown", "inference-unknown-confirm", `data-id="${esc(id)}"`, "primary")}` : ""}${record.status !== "pending" ? inferenceChargeDetails(record, runId) : ""}`);
  inferenceRecoveryView = {...view, preview};
  $("#detail-dialog").scrollTop = 0;
}

function confirmUnknownInference(id) {
  const view = inferenceRecoveryView;
  if (!view || view.id !== id || !view.preview.can_acknowledge || view.epoch !== state.epoch) return;
  $("#detail-dialog").close();
  let submitted = false;
  openForm("Mark outcome unknown", "Confirm the original runner has stopped. Funds remain held; billing review is a separate step.", [
    {name: "evidence_ref", label: "How did you check?", required: true, maxLength: 500,
      hint: "Reference the process, restart or incident you checked. Do not paste keys, prompts or customer data."},
    {name: "runner_stopped", label: "I checked that the original runner has stopped. I understand the provider outcome and charges may still be unknown.", type: "checkbox", required: true},
  ], "Mark unknown · keep funds held", async (values) => {
    if (state.epoch !== view.epoch || !connected()) throw new Error("Reconnect and review the request again.");
    if (submitted) throw new Error("Check the saved request before reviewing again.");
    submitted = true;
    let result;
    try {
      result = await post(`/v1/inference/requests/${id}/acknowledge-unknown`, {
        ...values, expected_digest: view.preview.expected_digest,
      });
    } catch (error) {
      if (state.epoch !== view.epoch || !connected()) return;
      showDetail("Check the saved request", "Recovery update unconfirmed", `<p class="method-note">The update was not confirmed. It may already be saved. Check the current request before taking another action. No model call was retried.</p><p>${esc(error.message)}</p>${comparisonReturn(view.runId)}${button("Check saved request", "inference-unknown-review", `data-id="${esc(id)}" data-run-id="${esc(view.runId)}"`, "primary")}`);
      return;
    }
    if (state.epoch !== view.epoch || !connected()) return;
    showDetail("Outcome marked unknown", "Request recovery", `${comparisonReturn(view.runId)}<p class="method-note">The local concurrency slot is available again. The request allowance stays used and funds remain held. Review provider billing evidence before recording a charge.</p>${inferenceChargeDetails(result, view.runId)}${rawDetails(result, "Request metadata")}`);
    refreshInference().then(() => { if (state.epoch === view.epoch) render(); }).catch(() => {});
  });
}

async function reconcileInferenceCharge(id, runId = "") {
  const record = await api(`/v1/inference/requests/${id}`);
  if (!record.budget || record.status === "pending")
    throw new Error("This request cannot be reconciled yet.");
  $("#detail-dialog").close();
  openForm(
    "Reconcile request charge",
    `Request ${short(id)} holds ${budgetMoney(record.budget.held_usd)}. Recording a charge replaces this hold and may release funds for new requests.`,
    [
      {
        name: "charge_usd",
        label: "Confirmed charge (USD)",
        required: true,
        value: record.budget.recorded_charge_usd || "",
        pattern: "[0-9]+(\\.[0-9]{1,6})?",
        maxLength: 20,
        hint: "Zero requires evidence of no charge. Do not copy a token estimate.",
      },
      {
        name: "evidence_ref",
        label: "Reconciliation evidence reference",
        required: true,
        maxLength: 500,
        hint: "A billing line or internal review reference. No credentials or raw bills.",
      },
      confirmation(
        "I checked the charge and understand that this updates available funds.",
      ),
    ],
    "Record charge",
    async (v) => {
      const result = await post(`/v1/inference/requests/${id}/charge`, {
        charge_usd: v.charge_usd,
        evidence_ref: v.evidence_ref,
        expected_revision: record.budget.revision,
      });
      await refreshInference();
      render();
      showDetail(
        `Request ${short(id)}`,
        "Charge recorded",
        `${comparisonReturn(runId)}${inferenceChargeDetails(result, runId)}${rawDetails(result, "Request metadata")}`,
      );
    },
  );
}

async function inferenceBudgetAction(action, element) {
  if (action === "inference-unknown-review")
    await reviewUnknownInference(element.dataset.id, element.dataset.runId || "");
  if (action === "inference-unknown-confirm") confirmUnknownInference(element.dataset.id);
  if (action === "inference-budgets") await showInferenceBudgets();
  if (action === "inference-budget-create") createInferenceBudget();
  if (action === "inference-budget-detail")
    await showInferenceBudget(
      element.dataset.name,
      Number(element.dataset.after || 0),
      element.dataset.runId || "",
    );
  if (action === "inference-budget-attach")
    await attachInferenceBudget(element.dataset.name, element.dataset.endpoint);
  if (action === "inference-budget-state")
    changeInferenceBudget(
      element.dataset.name,
      element.dataset.enabled === "true",
      element.dataset.runId || "",
    );
  if (action === "inference-charge")
    await reconcileInferenceCharge(element.dataset.id, element.dataset.runId || "");
}

function inferenceBudgetHolds(name, holds, after, runId = "") {
  return `<h3>Requests with held funds</h3>${holds.items.length ? `<div class="table-wrap"><table><thead><tr><th>Request</th><th>Status</th><th>Held</th></tr></thead><tbody>${holds.items.map((r) => `<tr><td><button class="row-button mono" data-action="inference-record" data-id="${r.id}" data-run-id="${esc(runId)}">${short(r.id)}</button><small>${esc(r.endpoint)}</small></td><td>${badge(r.status)}</td><td>${budgetMoney(r.budget.held_usd)}</td></tr>`).join("")}</tbody></table></div>` : "<p>No unreconciled requests on this page.</p>"}<div class="button-row">${after ? button("First page", "inference-budget-detail", `data-name="${esc(name)}" data-run-id="${esc(runId)}"`) : ""}${holds.next_cursor ? button("Next holds", "inference-budget-detail", `data-name="${esc(name)}" data-after="${holds.next_cursor}" data-run-id="${esc(runId)}"`) : ""}</div>`;
}
