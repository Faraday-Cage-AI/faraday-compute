// Cost planning reads saved evidence. It never dispatches models or changes budgets.
let workflowCostView = null;

function workflowCostCurrent(view) {
  return workflowCostView === view && view.epoch === state.epoch && connected() &&
    $("#detail-dialog").open && $("#workflow-cost-view")?.dataset.runId === view.id;
}

function workflowCostMoney(value) {
  if (!["number", "string"].includes(typeof value) || String(value).trim() === "" ||
      !Number.isFinite(Number(value))) return "Unknown";
  if (Number(value) > 0 && Number(value) < 0.00000001) return "&lt; $0.00000001";
  return "$" + esc(Number(value).toLocaleString(undefined, {maximumFractionDigits: 8}));
}

function workflowCostContent(data) {
  const run = data.basis.run_id, amounts = data.spec;
  const titles = Object.fromEntries(data.fields.map(f => [f.key, f.label]));
  Object.assign(titles, {complete_comparison: "Complete comparison", current_source_approval: "Current source approval",
    current_cost_basis: "Current charges", reviewed_request_charges: "Reviewed request charges"});
  const scenarioNames = {low: "Low", expected: "Expected", peak: "Peak"};
  return `<div id="workflow-cost-view" data-run-id="${esc(run)}">
    <div class="button-row">${button("Back to comparison", "env-report", `data-id="${esc(run)}"`, "text-button")}</div>
    <p class="hint">Planning estimates · ${esc(data.basis.evidence_kind)} · ${esc(data.basis.partition)} partition</p>
    ${data.stale ? '<p class="alert-box">Charges or source evidence changed. Totals are hidden until you review and save the current basis.</p>' : ""}
    ${data.basis.active ? '<p class="method-note">Let the comparison finish before saving a cost plan.</p>' : ""}
    <div class="button-row">${button("Edit volumes", "env-cost-volumes", data.basis.active ? "disabled" : "")}${button("Refresh", "env-cost-plan", `data-id="${esc(run)}"`)}${data.stale && !data.basis.active ? button("Use current charges", "env-cost-rebase") : ""}${data.record ? button("Download cost plan", "env-cost-download") + button("Download history", "env-cost-history") : ""}</div>
    <p class="hint">${Number(amounts.monthly_tasks_low).toLocaleString()} / ${Number(amounts.monthly_tasks_expected).toLocaleString()} / ${Number(amounts.monthly_tasks_peak).toLocaleString()} attempts per month · Setup spread over ${esc(amounts.amortization_months)} months${data.record ? ` · Saved version ${esc(data.revision)}` : " · Unsaved starting volumes"}</p>
    ${data.projection.rows.map(row => {
      const observed = data.basis.models.find(m => m.endpoint === row.endpoint);
      const entered = amounts.models.find(m => m.endpoint === row.endpoint);
      return `<section class="workflow-cost-model"><div class="section-title"><h3>${esc(row.endpoint)}</h3>${button("Edit costs", "env-cost-edit", `data-endpoint="${esc(row.endpoint)}" ${data.basis.active ? "disabled" : ""}`)}</div>
      <p class="hint">${esc(observed.passed)} / ${esc(observed.measured_trials)} measured trials passed · ${esc(observed.independent_tasks)} independent tasks · ${row.inference_billing === "included_in_hosting" ? "Request costs included in hosting" : workflowCostMoney(observed.inference_per_task_usd) + " measured request cost / task"}</p>
      <div class="table-wrap"><table><thead><tr><th>Monthly volume</th><th>Projected cost</th><th>Cost / passing task</th></tr></thead><tbody>${row.scenarios.map(s => `<tr><td>${scenarioNames[s.name]}<small>${Number(s.monthly_attempts).toLocaleString()} attempts</small></td><td><strong>${workflowCostMoney(s.monthly_usd)}</strong>${s.monthly_usd === null && s.entered_monthly_subtotal_usd !== null ? `<small>${workflowCostMoney(s.entered_monthly_subtotal_usd)} entered so far</small>` : ""}</td><td>${row.no_passing_trials ? "No passing trials" : workflowCostMoney(s.usd_per_passing_task)}</td></tr>`).join("")}</tbody></table></div>
      ${row.missing.length ? `<details class="cost-missing"><summary>${row.missing.length} missing ${row.missing.length === 1 ? "input" : "inputs"}</summary><p>${row.missing.map(k => esc(titles[k] || k)).join(" · ")}</p></details>` : ""}
      ${entered.reference ? `<p class="hint">Price date ${esc(entered.price_date)} · ${esc(entered.reference)}</p>` : ""}
      </section>`;
    }).join("")}
    <details><summary>Assumptions and breakdown</summary>
      <p>Monthly projections apply this run’s pass rate and average measured request charges to the selected volumes. Warm-up charges remain in the run report but are excluded from the projected per-task rate. Repeated trials do not add independent examples.</p>
      <p>Setup costs cover training and data preparation over the selected horizon. Hosting includes idle capacity; storage and platform fees are monthly. Review, tools, network, scoring, retries and fallback are per attempted task. Enter only incremental costs: use zero for a cost already included elsewhere and explain that allocation in the reference. Requests can be included in hosting to avoid counting the same compute twice.</p>
      <p>These assumptions do not prove capacity, cache behavior, production quality or a provider advantage. Prices and charges are operator-recorded, not provider-verified. No model is selected or deployed.</p>
      ${rawDetails(data.projection, "Monthly calculation")}
    </details>${data.record ? rawDetails(data.record, "Saved assumptions and charge snapshot") : ""}
  </div>`;
}

function renderWorkflowCosts(view) {
  showDetail("Cost plan", "Workflow comparison", workflowCostContent(view.data));
  workflowCostView = view;
  $("#detail-dialog").scrollTop = 0;
}

async function showWorkflowCosts(id) {
  const epoch = state.epoch;
  showDetail("Cost plan", "Workflow comparison", '<p id="workflow-cost-opening" role="status">Loading cost plan…</p>');
  const opening = managedOpening, slot = $("#workflow-cost-opening");
  const current = () => opening === managedOpening && epoch === state.epoch && connected() &&
    $("#detail-dialog").open && $("#workflow-cost-opening") === slot;
  try {
    const data = await api(`/v1/environments/reports/${id}/cost-plan`);
    if (current()) renderWorkflowCosts({id, epoch, data});
  } catch {
    if (current()) showDetail("Cost plan", "Workflow comparison",
      `<p class="alert-box">Cost details could not be loaded.</p><div class="button-row">${button("Try again", "env-cost-plan", `data-id="${esc(id)}"`)}${button("Back to comparison", "env-report", `data-id="${esc(id)}"`, "text-button")}</div>`);
  }
}

async function saveWorkflowCosts(view, spec) {
  if (!workflowCostCurrent(view)) throw new Error("Reopen the cost plan before saving.");
  const opening = managedOpening;
  const data = await post(`/v1/environments/reports/${view.id}/cost-plan`, {
    basis_digest: view.data.basis.digest, expected_revision: view.data.revision, spec,
  });
  if (!workflowCostCurrent(view) || opening !== managedOpening) return;
  view.data = data;
  renderWorkflowCosts(view);
}

function editWorkflowCostVolumes(view) {
  if (!workflowCostCurrent(view)) return;
  const values = view.data.spec;
  openForm("Monthly volume", "Planning assumptions. Saving does not start work or change a budget.", [
    ...[["low", "Low"], ["expected", "Expected"], ["peak", "Peak"]].map(([key, label]) => ({
      name: `monthly_tasks_${key}`, label: `${label} monthly attempts`, type: "number",
      value: values[`monthly_tasks_${key}`], min: 1, max: 1000000000, step: 1, required: true,
    })),
    {name: "amortization_months", label: "Spread setup costs over (months)", type: "number",
      value: values.amortization_months, min: 1, max: 60, step: 1, required: true},
  ], "Save volumes", async v => {
    if (v.monthly_tasks_low > v.monthly_tasks_expected || v.monthly_tasks_expected > v.monthly_tasks_peak)
      throw new Error("Put low, expected and peak volumes in increasing order.");
    await saveWorkflowCosts(view, {...values, ...v});
  });
  $("#action-form").dataset.workflowCost = "volumes";
}

function editWorkflowModelCosts(view, endpoint) {
  if (!workflowCostCurrent(view)) return;
  const model = view.data.spec.models.find(m => m.endpoint === endpoint);
  if (!model) return;
  const units = {setup: "USD over the setup horizon", monthly: "USD / month", per_task: "USD / attempted task"};
  openForm(`Costs · ${endpoint}`, "Blank means unknown. Enter 0 only for an included cost or no additional expense.", [
    ...view.data.fields.map(f => ({name: f.key, label: `${f.label} (${units[f.unit]})`,
      type: "number", value: model[f.key], min: 0, max: 1000000000, step: "0.000001"})),
    {name: "inference_billing", label: "Model requests", value: model.inference_billing, required: true,
      options: [{value: "request_charges", label: "Add measured request charges"},
        {value: "included_in_hosting", label: "Already included in hosting"}]},
    {name: "price_date", label: "Price date", type: "date", value: model.price_date, required: true},
    {name: "reference", label: "Price reference and allocations", type: "textarea", rows: 2,
      value: model.reference, maxLength: 2000, required: true,
      hint: "Quote, billing record or internal estimate. Explain shared costs and any zeroes."},
  ], "Save costs", async v => {
    const updated = {...model, ...v};
    for (const f of view.data.fields) updated[f.key] = v[f.key] ?? null;
    await saveWorkflowCosts(view, {...view.data.spec,
      models: view.data.spec.models.map(m => m.endpoint === endpoint ? updated : m)});
  });
  $("#action-form").dataset.workflowCost = "model";
}

async function workflowCostAction(action, b) {
  if (action === "env-cost-plan") return showWorkflowCosts(b.dataset.id);
  const view = workflowCostView;
  if (!view || !workflowCostCurrent(view)) return;
  if (action === "env-cost-volumes") editWorkflowCostVolumes(view);
  if (action === "env-cost-edit") editWorkflowModelCosts(view, b.dataset.endpoint);
  if (action === "env-cost-rebase") await saveWorkflowCosts(view, view.data.spec);
  if (action === "env-cost-download" || action === "env-cost-history") {
    const history = action === "env-cost-history";
    const data = await api(`/v1/environments/reports/${view.id}/cost-plan${history ? "/history" : ""}`);
    if (!workflowCostCurrent(view)) return;
    saveBlob(new Blob([json(data)], {type: "application/json"}),
      `workflow-cost-${history ? "history-" : ""}${view.id}.json`);
  }
}
