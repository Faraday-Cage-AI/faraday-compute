"use strict";

function workflowCollectionNotice(collection, label) {
  if (collection.unavailable)
    return `<p class="alert-box">${label} could not be loaded. Refresh this workflow to try again.</p>`;
  const damaged = collection.errors.length || collection.unreadable_records;
  return (damaged ? `<p class="alert-box">Some ${label.toLowerCase()} are unavailable or changed. This view is incomplete; ask the operator to inspect the saved records.</p>` : "") +
    (collection.truncated ? `<p class="hint">Showing the latest 50 ${label.toLowerCase()} for this data version.</p>` : "");
}

function workflowNextStep(e, activity) {
  const id = esc(e.id), source = activity.source_eligibility;
  if (!source.usable) return {
    title: "Review source permissions",
    text: "New comparisons and training are blocked until permissions are restored.",
    action: "",
  };
  if ([activity.comparisons, activity.drafts, activity.plans].some(c =>
    c.unavailable || c.errors.length || c.unreadable_records)) return {
    title: "Some records could not be loaded",
    text: "Refresh to check the latest state.",
    action: button("Refresh workflow", "env-open", `data-id="${id}"`, "primary"),
  };
  const running = activity.comparisons.items.find(r =>
    ["queued", "running", "stopping"].includes(r.state));
  if (running) return {
    title: "Comparison running",
    text: "",
    action: button("Follow comparison", "env-report", `data-id="${esc(running.id)}"`, "primary"),
  };
  if (!activity.comparisons.items.length) return {
    title: "Run a baseline",
    text: "Compare existing models on your held-out tasks.",
    action: button("Compare models", "env-compare", `data-id="${id}"`, "primary"),
  };
  const latest = activity.comparisons.items[0];
  return {
    title: "Review your results",
    text: "Check task success, tool coverage and cost.",
    action: button("Review latest comparison", "env-report", `data-id="${esc(latest.id)}"`, "primary"),
  };
}

function environmentWorkflow(e, activity) {
  if (!activity) return `<section class="workflow-overview"><h3>Saved work</h3><p class="alert-box">Could not load this workflow's saved work. Data details remain available below.</p>${button("Try again", "env-open", `data-id="${esc(e.id)}"`)}</section>`;
  const next = workflowNextStep(e, activity);
  const source = activity.source_eligibility;
  const disabled = sourceUseDisabled(source);
  const tally = (c, noun) => c.unavailable ? "Unavailable" : `${c.items.length}${c.truncated ? "+" : ""} ${noun}${c.items.length === 1 && !c.truncated ? "" : "s"}`;
  const emptyText = (c, noun) => c.errors.length || c.unreadable_records ? `No available ${noun} in this view.` : `No ${noun} yet.`;
  const methods = {sft_env: "Workflow SFT", grpo_env: "Workflow RL", sft: "SFT", dpo: "DPO", grpo: "GRPO", reward: "Reward model"};
  const comparisons = activity.comparisons.items.map(r => `<article class="workflow-record">
    <div><div class="button-row">${badge(r.state)}${badge(r.split)}${badge(r.evidence_kind)}</div><h4>${esc(r.models.join(" · "))}</h4><p>${esc(environmentProtocol(r.protocol))} · ${esc(timestamp(r.created_at))}</p>
    <div class="workflow-scores">${r.summary.map(s => `<span><strong>${esc(s.model)}</strong> ${s.passed} / ${s.planned_cases} tasks passed · ${s.completed_cases} evaluated${s.coverage_gaps ? ` · ${s.coverage_gaps} coverage gaps` : ""}</span>`).join("")}</div>
    <p class="hint">Budget held: ${budgetMoney(r.request_costs.held_usd)} · charges entered: ${budgetMoney(r.request_costs.recorded_charges_usd)}${r.request_costs.awaiting_charge_review ? ` · ${r.request_costs.awaiting_charge_review} awaiting charge review` : ""}${r.request_costs.unrecorded_accounting ? " · some accounting is missing" : ""}. Provider bill not verified.</p></div>
    ${button("View report", "env-report", `data-id="${esc(r.id)}"`)}</article>`).join("");
  const drafts = activity.drafts.items.map(d => `<article class="workflow-record"><div><h4>${esc(d.spec.name)}</h4><p>${esc(methods[d.spec.method] || d.spec.method)} · revision ${d.revision}${d.spec.model_choice ? ` · ${esc(d.spec.model_choice)}` : ""}</p><small>${esc(d.missing[0] || (d.plan_id ? "Job plan saved" : "Ready for compute setup"))}</small></div>${button("Resume draft", "training-draft-open", `data-id="${esc(d.id)}"`)}</article>`).join("");
  const plans = activity.plans.items.map(p => `<article class="workflow-record"><div><div class="button-row">${badge(p.status)}${p.draft_revision ? `<span class="hint">Draft revision ${p.draft_revision}</span>` : ""}</div><h4>${esc(p.name)}</h4><p>${esc(methods[p.method] || p.method)}${p.compute_budget ? ` · compute cap $${esc(p.compute_budget.max_compute_usd)}` : ""}</p></div>${button("Review job plan", "plan", `data-id="${esc(p.id)}"`)}</article>`).join("");
  return `<section class="workflow-overview" aria-label="Workflow overview">
    <div class="workflow-title"><h3>Saved work</h3>${button("Refresh workflow", "env-open", `data-id="${esc(e.id)}"`, "text-button")}</div>
    <div class="workflow-stages"><div><span>Reviewed data</span><strong>${e.counts.train + e.counts.dev + e.counts.test} tasks</strong><small>${e.counts.train} train · ${e.counts.dev} dev · ${e.counts.test} test</small></div><div><span>Comparisons</span><strong>${tally(activity.comparisons, "run")}</strong></div><div><span>Training</span><strong>${tally(activity.drafts, "draft")}</strong><small>${tally(activity.plans, "job plan")}</small></div></div>
    ${source.usable ? `<details class="workflow-permissions"><summary>${source.state === "eligible" ? "Source permissions checked" : "Review data permissions"}</summary>${sourcePermissionNote(source)}</details>` : sourcePermissionNote(source)}
    <div class="workflow-next"><div><h3>${next.title}</h3>${next.text ? `<p>${next.text}</p>` : ""}</div>${next.action}</div>
    <section class="workflow-section"><div class="workflow-section-head"><h3>Comparisons</h3>${button("New comparison", "env-compare", `data-id="${esc(e.id)}" ${disabled}`, "text-button")}</div>${workflowCollectionNotice(activity.comparisons, "Comparisons")}${comparisons || (!activity.comparisons.unavailable ? `<p class="muted">${emptyText(activity.comparisons, "comparisons")}</p>` : "")}</section>
    <section class="workflow-section"><div class="workflow-section-head"><h3>Learning drafts</h3><div class="button-row">${button("New SFT draft", "new-plan", `data-kind="training" data-method="sft_env" data-dataset="${esc(e.id)}" ${disabled}`, "text-button")}${button("New RL draft", "new-plan", `data-kind="training" data-method="grpo_env" data-dataset="${esc(e.id)}" ${disabled}`, "text-button")}</div></div>${workflowCollectionNotice(activity.drafts, "Learning drafts")}${drafts || (!activity.drafts.unavailable ? `<p class="hint">${emptyText(activity.drafts, "learning drafts")}</p>` : "")}</section>
    <section class="workflow-section"><h3>Training job plans</h3>${workflowCollectionNotice(activity.plans, "Job plans")}${plans || (!activity.plans.unavailable ? `<p class="muted">${emptyText(activity.plans, "job plans")}</p>` : "")}</section>
    <div class="workflow-compute"><div><h3>Training compute</h3><p>${activity.compute.cluster_configured ? "Configured · readiness not checked" : "Not configured"}</p></div>${button("Open deployment", "page", 'data-id="deployment"')}</div>
    <p class="hint">Refreshed ${esc(timestamp(activity.checked_at))}</p>
  </section>`;
}
