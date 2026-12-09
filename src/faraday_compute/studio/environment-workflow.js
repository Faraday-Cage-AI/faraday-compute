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
    text: "New comparisons and training are blocked. Existing work remains available for review.",
    action: "",
  };
  if ([activity.comparisons, activity.drafts, activity.plans].some(c =>
    c.unavailable || c.errors.length || c.unreadable_records)) return {
    title: "Check the saved work",
    text: "Some records could not be read. Refresh before deciding what to run next.",
    action: button("Refresh workflow", "env-open", `data-id="${id}"`, "primary"),
  };
  const running = activity.comparisons.items.find(r =>
    ["queued", "running", "stopping"].includes(r.state));
  if (running) return {
    title: "Your comparison is in progress",
    text: "Open the saved report to follow results or stop after the current request.",
    action: button("Follow comparison", "env-report", `data-id="${esc(running.id)}"`, "primary"),
  };
  if (!activity.comparisons.items.length) return {
    title: "Measure an existing model first",
    text: "Test held-out tasks with a request limit and budget. You may already have a model that does the job.",
    action: button("Compare models", "env-compare", `data-id="${id}"`, "primary"),
  };
  const latest = activity.comparisons.items[0];
  return {
    title: "Review the comparison before training",
    text: "Check task success, tool coverage and request costs. Keep an existing model if tuning adds no value.",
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
  const drafts = activity.drafts.items.map(d => `<article class="workflow-record"><div><h4>${esc(d.spec.name)}</h4><p>${esc(methods[d.spec.method] || d.spec.method)} · revision ${d.revision} · ${esc(d.spec.model_choice || "Choose a model later")}</p><small>${esc(d.missing[0] || (d.plan_id ? "Job plan saved; open it to review execution" : "Connect compute when ready"))}</small></div>${button("Resume draft", "training-draft-open", `data-id="${esc(d.id)}"`)}</article>`).join("");
  const plans = activity.plans.items.map(p => `<article class="workflow-record"><div><div class="button-row">${badge(p.status)}${p.draft_revision ? `<span class="hint">Draft revision ${p.draft_revision}</span>` : ""}</div><h4>${esc(p.name)}</h4><p>${esc(methods[p.method] || p.method)}${p.compute_budget ? ` · compute cap $${esc(p.compute_budget.max_compute_usd)}` : ""}</p><small>Saved plan state. Open the plan to check the cluster.</small></div>${button("Review job plan", "plan", `data-id="${esc(p.id)}"`)}</article>`).join("");
  return `<section class="workflow-overview" aria-label="Workflow overview">
    <div class="workflow-title"><div><span class="eyebrow">YOUR WORKFLOW</span><h3>Pick up where you left off.</h3><p>Saved work for data version <code>${esc(short(e.id))}</code>.</p></div>${button("Refresh workflow", "env-open", `data-id="${esc(e.id)}"`, "text-button")}</div>
    <div class="workflow-stages"><div><span>01 · Reviewed data</span><strong>${e.counts.train + e.counts.dev + e.counts.test} tasks</strong><small>${source.usable ? "Training and test groups separated" : "Source permissions need attention"}</small></div><div><span>02 · Compare</span><strong>${tally(activity.comparisons, "saved run")}</strong><small>Measured results live in each report</small></div><div><span>03 · Train if useful</span><strong>${tally(activity.drafts, "learning draft")}</strong><small>${tally(activity.plans, "job plan")} · training checked separately</small></div></div>
    ${source.usable ? `<details class="workflow-permissions"><summary>${source.state === "eligible" ? "Source permissions checked" : "Review data permissions"}</summary>${sourcePermissionNote(source)}</details>` : sourcePermissionNote(source)}
    <div class="workflow-next"><div><span class="eyebrow">NEXT STEP</span><h3>${next.title}</h3><p>${next.text}</p></div>${next.action}</div>
    <section class="workflow-section"><div class="workflow-section-head"><h3>Comparisons</h3>${button("New comparison", "env-compare", `data-id="${esc(e.id)}" ${disabled}`, "text-button")}</div>${workflowCollectionNotice(activity.comparisons, "Comparisons")}${comparisons || (!activity.comparisons.unavailable ? `<p class="muted">${emptyText(activity.comparisons, "comparisons")}</p>` : "")}</section>
    <section class="workflow-section"><div class="workflow-section-head"><h3>Learning drafts</h3><div class="button-row">${button("New SFT draft", "new-plan", `data-kind="training" data-method="sft_env" data-dataset="${esc(e.id)}" ${disabled}`, "text-button")}${button("New RL draft", "new-plan", `data-kind="training" data-method="grpo_env" data-dataset="${esc(e.id)}" ${disabled}`, "text-button")}</div></div><p class="muted">Save your choices now. Add a model, compute and budget when ready.</p>${workflowCollectionNotice(activity.drafts, "Learning drafts")}${drafts || (!activity.drafts.unavailable ? `<p class="hint">${emptyText(activity.drafts, "learning drafts")}</p>` : "")}</section>
    <section class="workflow-section"><h3>Training job plans</h3>${workflowCollectionNotice(activity.plans, "Job plans")}${plans || (!activity.plans.unavailable ? `<p class="muted">${emptyText(activity.plans, "job plans")} Start from a learning draft when training is justified.</p>` : "")}</section>
    <div class="workflow-compute"><div><h3>${activity.compute.cluster_configured ? "Check training compute" : "Training compute can be connected later"}</h3><p>${activity.compute.cluster_configured ? "A cluster context is configured. Check its current readiness and permissions before running." : "Keep preparing data and learning choices. Managed compute is the default product path; your own VPC is optional."}</p><small>Completed training, model export and serving still need verification. This page does not check the cluster or start workloads.</small></div>${button("Open deployment", "page", 'data-id="deployment"')}</div>
    <p class="hint">Refreshed ${esc(timestamp(activity.checked_at))}. Recent records only; draft edits and new runs appear when you reopen or refresh.</p>
  </section>`;
}
