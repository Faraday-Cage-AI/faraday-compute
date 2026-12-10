// Analyse saved pairs on demand. Reading results never submits model work.
let pairedResultView = null;

function pairedResultValue(key, value, difference = false) {
  if (value === null || value === undefined || !Number.isFinite(Number(value))) return "Unknown";
  const n = Number(value), sign = difference && n > 0 ? "+" : "";
  if (key === "pass_rate") return `${sign}${(n * 100).toFixed(1)}${difference ? " pp" : "%"}`;
  if (key === "rollout_p95_ms") return `${sign}${n.toLocaleString(undefined,{maximumFractionDigits:1})} ms`;
  return `${sign}${n < 0 ? "−" : ""}$${Math.abs(n).toLocaleString(undefined,{maximumSignificantDigits:5})}`;
}

function pairedResultContent(data) {
  const unavailable = {source_unavailable:"The source is unavailable or its approval changed.",
    incomplete_comparison:"Finish the comparison and verify every planned trial first.",
    evidence_unavailable:"The saved evidence could not be verified.",unpaired_trials:"The saved trials do not form matching pairs."};
  if (data.state !== "analysed") return `<p class="alert-box">${esc(unavailable[data.reason] || "Comparison unavailable.")}</p>`;
  const labels = {pass_rate:"Pass rate",rollout_p95_ms:"Recorded rollout p95",cost_per_pass_usd:"Estimated cost / pass"};
  const reasons = {missing_costs_or_no_passes:"Review costs and passing trials",missing_timings:"Timing missing",
    too_few_groups:"More groups needed",undefined_resamples:"Some samples undefined",insufficient_variation:"Too little variation",
    interval_crosses_zero:"Difference unclear"};
  return `<p class="hint">${esc(data.groups)} independent groups · ${esc(data.trials_per_model)} measured trials / model · ${esc(data.evidence_kind)} · Exploratory</p>
    ${data.groups < data.method.minimum_groups ? `<p class="hint">Uncertainty needs at least ${esc(data.method.minimum_groups)} groups. Repeats do not add groups.</p>` : ""}
    ${data.rows.map(row => `<section class="detail-section"><h3>${esc(row.candidate)} vs ${esc(data.baseline)}</h3>
      <div class="table-wrap"><table class="paired-result-table"><thead><tr><th>Measure</th><th>Change</th><th>Uncertainty range</th></tr></thead><tbody>${row.metrics.map(m => `<tr><td><strong>${labels[m.key] || esc(m.key)}</strong><small>${pairedResultValue(m.key,m.baseline)} → ${pairedResultValue(m.key,m.candidate)}</small></td><td data-label="Change">${pairedResultValue(m.key,m.difference,true)}</td><td data-label="Uncertainty range">${m.interval ? `${pairedResultValue(m.key,m.interval.low,true)} to ${pairedResultValue(m.key,m.interval.high,true)}` : "Unavailable"}<small>${esc(reasons[m.reason] || (m.direction === "higher" ? "Higher in this analysis" : m.direction === "lower" ? "Lower in this analysis" : "Difference unclear"))}</small></td></tr>`).join("")}</tbody></table></div></section>`).join("")}
    ${data.cost_assumptions.state !== "current" ? `<p class="hint">${data.cost_assumptions.state === "stale" ? "The cost plan needs review after evidence changed." : "Add a cost plan to compare total estimated cost."}</p>${button("Review cost plan", "env-cost-plan", `data-id="${esc(data.run_id)}"`, "text-button")}` : `<p class="hint">Cost: ${data.cost_assumptions.kind === "frozen_evaluation_rules" ? "frozen evaluation assumptions" : `plan version ${esc(data.cost_assumptions.revision)}`} · ${esc(Number(data.cost_assumptions.monthly_tasks).toLocaleString())} tasks / month</p>`}
    <details><summary>Method and limits</summary><p>Changes are candidate minus baseline. Positive pass-rate change is higher quality; negative time or cost is lower. pp means percentage points. A range crossing zero is inconclusive.</p>
    <p>Approximate 95% family intervals use paired group resampling and a Bonferroni adjustment across all model pairs and these three measures. Every task and repeat in a business group moves together. The 20-group minimum is a product floor, not a guarantee of accuracy. Identical or undefined resamples do not produce an interval.</p>
    <p>Independent, representative groups are assumed. This is exploratory analysis after observing results, not a pre-agreed relative test or release recommendation. It does not adjust for comparisons across runs or changing the sample.</p>
    <p>Warm-up is excluded. Rollout time excludes live tools and Harbor verification. Cost uses fixed reviewed assumptions at expected volume and measured request charges, including failed trials. Uncertainty covers sampled tasks, not prices, invoices, capacity or future traffic. Source approval and charge corrections are checked when refreshed.</p></details>
    <p class="hint">Checked ${esc(timestamp(data.checked_at))}</p>`;
}

function pairedViewCurrent(view) {
  return pairedResultView === view && view.epoch === state.epoch && connected() &&
    view.opening === managedOpening && $("#detail-dialog").open;
}

async function showPairedResults(id, baseline = "") {
  stopEnvironmentPolling();
  showDetail("Compare with baseline", "Saved results", '<p role="status">Comparing saved trials…</p>');
  const view = {id,epoch:state.epoch,opening:managedOpening};
  pairedResultView = view;
  try {
    const data = await api(`/v1/environments/reports/${id}/paired-comparison${baseline ? `?baseline=${encodeURIComponent(baseline)}` : ""}`);
    if (!pairedViewCurrent(view)) return;
    view.data = data;
    showDetail("Compare with baseline", "Saved results", `<div class="button-row">${button("Back to report", "env-report", `data-id="${esc(id)}"`, "text-button")}${button("Download comparison", "env-paired-download", `data-id="${esc(id)}"`, "text-button")}</div>
      <form id="paired-result-form" class="paired-result-form"><label for="paired-baseline">Baseline</label><div class="button-row"><select id="paired-baseline" name="baseline">${data.models.map(model=>`<option value="${esc(model)}" ${model === data.baseline ? "selected" : ""}>${esc(model)}</option>`).join("")}</select><button type="submit" class="secondary">Update comparison</button></div></form>${pairedResultContent(data)}`);
    view.opening = managedOpening;
    $("#paired-result-form").addEventListener("submit", event => {
      event.preventDefault();
      if (pairedViewCurrent(view)) showPairedResults(id,$("#paired-baseline").value);
    });
    $("#detail-dialog").scrollTop = 0;
  } catch (error) {
    if (!pairedViewCurrent(view)) return;
    showDetail("Compare with baseline", "Saved results", `<p class="alert-box">${esc(error.message)}</p>${button("Try again", "env-paired-open", `data-id="${esc(id)}"`)}`);
    view.opening = managedOpening;
  }
}

async function workflowComparisonAction(action,b) {
  if (action === "env-paired-open") return showPairedResults(b.dataset.id);
  if (action === "env-paired-download") {
    const view = pairedResultView;
    if (view && pairedViewCurrent(view) && view.data && view.id === b.dataset.id)
      saveBlob(new Blob([json(view.data)],{type:"application/json"}),`paired-comparison-${view.id}.json`);
  }
}
