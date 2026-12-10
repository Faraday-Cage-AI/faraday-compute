// Frozen criteria use the existing preview and explicit run approval.
async function showWorkflowRules(id) {
  const epoch = state.epoch;
  showDetail("Evaluation rules", "Final test", '<p id="workflow-rules-loading" role="status">Loading rules…</p>');
  const opening = managedOpening;
  const current = () => epoch === state.epoch && connected() && opening === managedOpening &&
    $("#detail-dialog").open && $("#workflow-rules-loading");
  try {
    const data = await api(`/v1/environments/${id}/evaluation-policies`);
    if (!current()) return;
    showDetail("Evaluation rules", "Final test", `<div class="button-row">${button("Back to workflow", "env-open", `data-id="${esc(id)}"`, "text-button")}${!data.test_used ? button("Prepare final test", "env-rules-prepare", `data-id="${esc(id)}"`) : ""}</div>
      <p class="hint">${data.test_used ? "This test partition has already been used. Open its saved report." : "Freeze the model choices, test tasks and thresholds before the final comparison."}</p>
      ${data.policies.length ? `<div class="table-wrap"><table><thead><tr><th>Rules</th><th>Models</th><th>State</th></tr></thead><tbody>${data.policies.map(r => `<tr><td><button class="row-button" data-action="env-rules-review" data-id="${esc(r.id)}">${esc(r.name)}</button><small>${esc(date(r.created_at))}</small></td><td>${r.comparison.models.map(esc).join(" · ")}</td><td>${r.run_id ? "Used" : data.test_used ? "Test used by another run" : "Ready for preview"}</td></tr>`).join("")}</tbody></table></div>` : '<p class="muted">No rules saved yet.</p>'}
      ${data.truncated ? '<p class="hint">Showing the 50 most recent rule sets.</p>' : ""}`);
  } catch (error) {
    if (current()) showDetail("Evaluation rules", "Final test", `<p class="alert-box">${esc(error.message)}</p>${button("Try again", "env-rules-open", `data-id="${esc(id)}"`)}`);
  }
}

async function reviewWorkflowRule(id) {
  const epoch = state.epoch, opening = managedOpening;
  const current = () => epoch === state.epoch && connected() && opening === managedOpening && $("#detail-dialog").open;
  const record = await api(`/v1/environments/evaluation-policies/${id}`);
  if (!current()) return;
  if (record.run_id) return showEnvironmentReport(record.run_id);
  const plan = await post(`/v1/environments/${record.environment_id}/benchmark-plan`,
    {...record.comparison, evaluation_policy_id: record.id});
  if (current()) showEnvironmentPreview(record.environment_id, plan);
}

async function freezeWorkflowCriteria() {
  const preview = state.environmentPreview, epoch = state.epoch, opening = managedOpening;
  if (!preview || preview.started || preview.plan.spec.split !== "test" || preview.plan.evaluation_policy) return;
  const current = () => preview === state.environmentPreview && epoch === state.epoch && connected() &&
    $("#detail-dialog").open && opening === managedOpening;
  const options = await api(`/v1/environments/${preview.id}/evaluation-policies?max_cases=${preview.plan.spec.max_cases}`);
  if (!current()) return;
  if (options.test_used) throw new Error("This test partition was already used. Open its existing report.");
  const groups = new Set(options.task_set.tasks.map(t => t.group)).size;
  const tools = [...new Set(options.task_set.tasks.flatMap(t => t.tools))].sort();
  const costPlans = options.cost_plans.filter(r => r.spec.models.map(m => m.endpoint).sort().join("\n") ===
    [...preview.plan.spec.models].sort().join("\n"));
  const requestId = crypto.randomUUID();
  openForm("Set final-test criteria", "Saving freezes these choices. Review the comparison separately before any model calls.", [
    slugField("name", "Name", "final-test"),
    {name:"min_pass_rate",label:"Minimum pass rate (%)",type:"number",value:90,min:0,max:100,step:0.1,required:true},
    {name:"min_independent_groups",label:"Minimum independent groups",type:"number",value:1,min:1,max:groups,required:true,
      hint:`${groups} groups in the selected test tasks. Repeated trials do not add independent groups.`},
    {name:"independence_ref",label:"Test independence review",type:"textarea",rows:2,maxLength:2000,required:true,
      hint:"Link or reference to the review confirming this test set was kept out of training and model selection."},
    {name:"independence_reviewed",label:"I reviewed test independence and these criteria before using this test set.",type:"checkbox",required:true},
    {name:"max_rollout_p95_ms",label:"Maximum recorded rollout p95 (ms)",type:"number",min:0.001,max:1e9,step:0.001,advanced:true,
      hint:"Includes the model's recorded task rollout, not live ERP/tool latency."},
    {name:"min_group_confidence",label:"Minimum group pass-rate lower bound (%)",type:"number",min:0,max:100,step:0.1,advanced:true,
      hint:"95% Wilson lower bound. A group passes only when every measured trial in it passes."},
    {name:"critical_tasks",label:"Tasks that must always pass",type:"choices",value:[],advanced:true,
      options:options.tasks.map(t => ({value:t.id,label:t.label}))},
    ...tools.map((tool,i) => ({name:`tool_${i}`,label:`${tool} · minimum pass rate (%)`,type:"number",min:0,max:100,step:0.1,advanced:true})),
    ...(costPlans.length ? [
      {name:"cost_plan",label:"Development cost assumptions",value:"",advanced:true,
        options:[{value:"",label:"No cost criterion"},...costPlans.map((r,i)=>({value:String(i),label:`Version ${r.revision} · ${short(r.run_id)}`}))]},
      {name:"max_cost_per_pass_usd",label:"Maximum estimated cost per passing task (USD)",type:"number",min:0,max:1e9,step:0.000001,advanced:true,
        hint:"Uses the frozen cost assumptions and final-test outcomes at expected monthly volume."},
    ] : []),
  ], "Save criteria", async values => {
    const formCurrent = () => epoch === state.epoch && connected() && preview === state.environmentPreview &&
      formOpening === managedOpening && $("#action-dialog").open && $("#action-form").dataset.workflowEvaluation === requestId;
    if (!formCurrent()) throw new Error("Reopen the comparison before saving criteria.");
    const rate = value => (Number(value) / 100).toFixed(6);
    const criteria = {min_pass_rate:rate(values.min_pass_rate), min_independent_groups:values.min_independent_groups,
      independence_ref:values.independence_ref, independence_reviewed:values.independence_reviewed,
      critical_tasks:values.critical_tasks || [], tool_slices:tools.flatMap((tool,i)=>values[`tool_${i}`] === undefined ? [] :
        [{tool,min_pass_rate:rate(values[`tool_${i}`])}])};
    if (values.max_rollout_p95_ms !== undefined) criteria.max_rollout_p95_ms = values.max_rollout_p95_ms;
    if (values.min_group_confidence !== undefined) criteria.min_group_confidence = rate(values.min_group_confidence);
    const cost = (values.cost_plan === undefined || values.cost_plan === "") ? null : costPlans[Number(values.cost_plan)];
    if (Boolean(cost) !== (values.max_cost_per_pass_usd !== undefined))
      throw new Error("Choose a cost plan and a cost ceiling together.");
    if (cost) Object.assign(criteria, {cost_plan:{run_id:cost.run_id,revision:cost.revision,digest:cost.digest},
      max_cost_per_pass_usd:String(values.max_cost_per_pass_usd)});
    const record = await post(`/v1/environments/${preview.id}/evaluation-policies`, {id:requestId,name:values.name,
      comparison:preview.plan.spec,approved_plan:preview.plan.approval_digest,criteria});
    if (!formCurrent()) return;
    const plan = await post(`/v1/environments/${preview.id}/benchmark-plan`, {...record.comparison,evaluation_policy_id:record.id});
    if (formCurrent()) showEnvironmentPreview(preview.id, plan);
  }, {advancedLabel:"Critical tasks, tool coverage, latency and cost"});
  const formOpening = managedOpening;
  $("#action-form").dataset.workflowEvaluation = requestId;
}

async function workflowEvaluationAction(action, b) {
  if (action === "env-rules-open") return showWorkflowRules(b.dataset.id);
  if (action === "env-rules-prepare") return compareEnvironment(b.dataset.id, {split:"test"});
  if (action === "env-rules-review") return reviewWorkflowRule(b.dataset.id);
  if (action === "env-rules-freeze") return freezeWorkflowCriteria();
  if (action === "env-rules-download") {
    const epoch = state.epoch;
    const data = await api(`/v1/environments/evaluation-policies/${b.dataset.id}`);
    if (epoch === state.epoch && connected()) saveBlob(new Blob([json(data)], {type:"application/json"}), `evaluation-rules-${data.id}.json`);
  }
}
