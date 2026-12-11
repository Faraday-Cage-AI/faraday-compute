"use strict";

function inferenceSetupSummary(config, budget) {
  return `${kv([
    ["Endpoint", esc(config.name)], ["Destination", esc(config.base_url)],
    ["Model / revision", `${esc(config.model)} · ${esc(config.model_revision)}`],
    ["Reasoning", esc(config.reasoning_effort || "Model default")],
    ["Sampling", config.temperature == null ? "Model default" : `Temperature ${esc(config.temperature)}`],
    ...(config.pricing ? [["Cached input / 1M", config.pricing.cached_input_usd_per_million == null ? "All input at standard rate" : `$${esc(config.pricing.cached_input_usd_per_million)}`]] : []),
    ["Authentication", config.aws ? `AWS IAM · ${esc(config.aws.account_id)} · ${esc(config.aws.region)}` : `Host variable ${esc(config.api_key_env)}`],
    ["Network", config.aws?.private_route ? `VPC ${esc(config.aws.private_route.vpc_id)} · ${esc(config.aws.private_route.endpoint_id)}` : config.aws ? "Regional AWS endpoint; private route not required" : "Configured URL; network access not checked"],
    ...(config.aws?.inference_profile ? [["Processing regions", config.aws.inference_profile.destination_regions.map(esc).join(", ")], ["Routing review", config.aws.inference_profile.reviewed_sha256 ? "Digest recorded; checked before every request" : "Review required before requests"]] : []),
    ["Budget", esc(budget?.config.name || config.budget || "Attach before sending")],
    ["Request allowance", String(config.limits.max_requests)],
    ["Input / output", `${config.limits.max_input_chars} characters / ${config.limits.max_output_tokens} tokens`],
    ["Concurrency / timeout", `${config.limits.max_concurrency} in flight / ${config.limits.timeout_seconds} seconds`],
    ["Tools", config.tool_calling === "native" ? `Native · ${esc(config.chat_template_ref)}` : "Text only"],
    ["Data permission", esc(config.data_policy_ref)],
  ])}${inferenceCaptureDetails(config)}${budget ? `<p class="hint">${budgetMoney(budget.available_usd)} available of ${budgetMoney(budget.config.max_usd)}. Reserve ${budgetMoney(budget.config.reserve_per_request_usd)} per request. ${budget.enabled ? "" : "Budget paused."} ${budget.can_dispatch ? "" : "Requests are currently blocked by the budget."} Budget balances can change; this is not a provider billing cap.</p>` : '<p class="hint">An available shared budget is required before sending a request.</p>'}${config.pricing ? `<p class="hint">Token rates: $${esc(config.pricing.input_usd_per_million)} input / $${esc(config.pricing.output_usd_per_million)} output per million. Reviewed ${esc(config.pricing.reviewed_on)} · ${esc(config.pricing.source)}.</p>` : '<p class="hint">Token prices are not configured. Cost estimates remain unknown.</p>'}`;
}

function inferenceSetupCommands(record) {
  // Only server-validated UUIDs and digests enter the shell command.
  if (!/^[a-f0-9-]{36}$/.test(record.id) || !/^[a-f0-9]{64}$/.test(record.digest))
    throw new Error("Reopen a valid saved setup before copying host commands.");
  const preview = `faraday inference setup apply ${record.id} --expected-digest ${record.digest}`;
  return {preview, approve: `${preview} --approve`};
}

async function showInferenceSetups() {
  const epoch = state.epoch;
  const records = await api("/v1/inference/setups");
  if (epoch !== state.epoch) return;
  const rows = records.items.map(record => `<tr><td><button class="row-button" data-action="inference-saved-open" data-id="${esc(record.id)}">${esc(record.config.name)}</button><small>${esc(record.config.model)}</small></td><td>${badge(record.status === "draft" ? "Awaiting host approval" : record.status)}<small>Version ${record.revision}</small></td><td>${esc(date(record.updated_at))}</td></tr>`).join("");
  showDetail("Saved model setups", "INFERENCE", `<p>Save your choices here. A host operator reviews the exact version before registering the destination.</p><div class="button-row">${button("New setup", "inference-setup", "", "primary")}${button("Refresh setups", "inference-saved-list")}</div>${records.errors.length ? '<p class="alert-box">Some setups failed an integrity check. Ask the operator to inspect the store.</p>' : ""}${rows ? `<div class="table-wrap"><table><thead><tr><th>Model</th><th>Status</th><th>Saved</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<div class="empty-state"><h3>Set up your first model</h3><p>Choose a destination, data permissions and limits. Connect AWS and approve the setup when ready.</p></div>'}<p class="hint">Latest 200 setups. Credentials stay on the host. Saving sends no model request.</p>`);
}

function reviewInferenceSetup(config, notice = "") {
  const chat = state.inference;
  chat.configuration = config;
  if (!chat.setupSave || JSON.stringify(chat.setupSave.config) !== JSON.stringify(config))
    chat.setupSave = {id: chat.setupEditing?.id || crypto.randomUUID(), config, expected_digest: chat.setupEditing?.digest};
  const pending = chat.setupSave;
  showDetail("Review model setup", "NOT YET CONFIRMED SAVED", `${notice ? `<p class="alert-box" role="alert">${esc(notice)}</p>` : ""}<p>Save these choices to return to them later. Registration is a separate host step.</p>${inferenceSetupSummary(config)}<div class="button-row">${pending.conflict ? "" : button(pending.uncertain ? "Retry same save" : "Save setup", "inference-saved-save", "", "primary")}${pending.uncertain ? button("Check save", "inference-saved-check", "", pending.conflict ? "primary" : "") : button("Edit choices", "inference-saved-edit-choices")}</div>${rawDetails(config, "Configuration to save")}`);
}

async function saveInferenceSetup() {
  const pending = state.inference.setupSave, epoch = state.epoch;
  if (!pending) return;
  const path = `/v1/inference/setups${pending.expected_digest ? `/${pending.id}` : ""}`;
  try {
    const body = pending.expected_digest ? {config: pending.config, expected_digest: pending.expected_digest} : {id: pending.id, config: pending.config};
    const record = await api(path, {method: pending.expected_digest ? "PATCH" : "POST", body: JSON.stringify(body)});
    if (epoch !== state.epoch) return;
    state.inference.setupSave = null;
    showSavedInferenceSetup(record);
  } catch (error) {
    if (epoch !== state.epoch) return;
    pending.uncertain = ![400, 413, 422].includes(error.status);
    pending.conflict = error.status === 409;
    reviewInferenceSetup(pending.config, error.status === 409 ? "This setup changed. Check the saved version before editing again." : pending.uncertain ? "The save was not confirmed. Check the saved version, or retry this same save. No model was called." : error.message);
  }
}

function showSavedInferenceSetup(record) {
  const chat = state.inference, config = record.config;
  chat.setupRecord = record;
  chat.configuration = config;
  chat.setupEditing = null;
  const registered = record.status === "registered", draft = record.status === "draft";
  const commands = inferenceSetupCommands(record);
  const next = registered
    ? `<div class="method-note"><strong>Registered on the host</strong><p>The destination is saved. Check credentials, connectivity and the budget before sending.</p>${button("Use this endpoint", "inference-saved-use", "", "primary")}</div>`
    : draft ? `<div class="method-note"><strong>Next: approve on the host</strong><p>Use the same installation, <code>FARADAY_DATA_DIR</code> and <code>FARADAY_TENANT</code> as this Studio. Preview version ${record.revision}, then approve it after reviewing the destination and data permission.</p><pre class="code">${esc(commands.preview)}</pre>${button("Copy preview command", "inference-saved-copy", 'data-code="preview"')}<pre class="code">${esc(commands.approve)}</pre>${button("Copy approval command", "inference-saved-copy", 'data-code="approve"')}<p class="hint">These commands make no model request and create no cloud resources. Registration keeps the name, destination and limits fixed. Repeating approval returns the original receipt without resetting usage.</p></div>`
    : '<p class="method-note">This setup was withdrawn. Its old approval command will fail. Start a new setup when ready.</p>';
  showDetail(config.name, `SAVED MODEL SETUP · VERSION ${record.revision}`, `${badge(registered ? "Registered" : draft ? "Awaiting host approval" : "Withdrawn", registered ? "good" : "")}<p class="hint">Saved ${esc(timestamp(record.updated_at))} · Workspace ${esc(record.tenant)}</p>${record.registration_blocker ? `<p class="alert-box">${esc(record.registration_blocker)}</p>` : ""}${inferenceSetupSummary(config, record.budget)}${next}${config.aws ? '<p class="hint">Use the host’s AWS workload role or configured profile. The AWS connection check is available after registration.</p>' : `<p class="hint">Set <code>${esc(config.api_key_env)}</code> through the host’s secret manager. Never enter its value here.</p>`}<div class="button-row">${button("Check status", "inference-saved-open", `data-id="${esc(record.id)}"`)}${draft ? button("Edit setup", "inference-saved-edit") + button("Withdraw setup", "inference-saved-withdraw", "", "text-button") : ""}${button("Saved setups", "inference-saved-list", "", "text-button")}</div><details><summary>Version and history</summary><p class="hint">Approval requires this exact digest. Editing invalidates older commands.</p><pre class="code">${esc(record.digest)}</pre>${button("View history", "inference-saved-history")}${rawDetails(record.receipt, "Approval receipt")}</details><details><summary>Configuration and manual setup</summary>${button("Download endpoint.json", "inference-download")}${config.aws ? button("Review AWS access plan", "inference-saved-plan") : ""}${rawDetails(config, "Endpoint JSON")}</details>`);
}

function inferenceSetupFields(config) {
  const fields = {...config, sampling: config.temperature === null ? "default" : "zero", auth_mode: config.aws ? "iam" : "key", network_mode: config.aws?.private_route ? "private" : "regional", aws_routing: config.aws?.inference_profile ? "profile" : "regional", region: config.aws?.region || new URL(config.base_url).hostname.split(".")[1], capture_metadata: !!config.trace};
  for (const group of ["limits", "pricing", "trace", "aws"])
    for (const [name, value] of Object.entries(config[group] || {}))
      if (!["private_route", "inference_profile"].includes(name)) fields[`${group}.${name}`] = value;
  for (const [name, value] of Object.entries(config.aws?.private_route || {})) fields[`aws.private_route.${name}`] = value;
  for (const [name, value] of Object.entries(config.aws?.inference_profile || {})) fields[`aws.inference_profile.${name}`] = Array.isArray(value) ? value.join(", ") : value;
  return fields;
}

function editInferenceSetup(record) {
  state.inference.setupEditing = record;
  state.inference.setupSave = null;
  // A JSON editor preserves imported capture policies and provider-specific values.
  const trace = record.config.trace;
  const importedTrace = trace && (trace.consent || trace.code_revision || trace.model || trace.release || trace.source_kind !== "inference" || trace.source_ref !== `inference:${record.config.name}`);
  if (importedTrace || ![0, null].includes(record.config.temperature)) {
    $("#detail-dialog").close();
    openForm("Edit saved configuration", "Keep the complete imported policy. Review and save a new version; the old host command will no longer approve it.", [{name: "config", label: "Endpoint JSON", type: "json", value: record.config, required: true}], "Review changes", async values => reviewInferenceSetup(values.config));
  } else {
    state.inference.setupDraft = inferenceSetupFields(record.config);
    return inferenceSetup();
  }
}

async function inferenceSavedAction(action, element) {
  const chat = state.inference, epoch = state.epoch;
  if (action === "inference-saved-list") return showInferenceSetups();
  if (action === "inference-saved-save") return saveInferenceSetup();
  if (action === "inference-saved-open" || action === "inference-saved-check") {
    const id = action === "inference-saved-check" ? chat.setupSave?.id : element.dataset.id;
    if (!id) return;
    try {
      const record = await api(`/v1/inference/setups/${id}`);
      if (epoch !== state.epoch) return;
      chat.setupSave = null;
      showSavedInferenceSetup(record);
    } catch (error) {
      if (epoch !== state.epoch) return;
      if (action === "inference-saved-check" && error.status === 404)
        reviewInferenceSetup(chat.setupSave.config, "No saved record was found at this check. Retry the same save; it uses the same ID.");
      else throw error;
    }
  }
  if (action === "inference-saved-edit-choices") {
    if (chat.setupEditing) return editInferenceSetup({...chat.setupEditing, config: chat.configuration});
    return inferenceSetup();
  }
  if (action === "inference-saved-edit" && chat.setupRecord?.status === "draft") return editInferenceSetup(chat.setupRecord);
  const record = chat.setupRecord;
  if (!record) return;
  if (action === "inference-saved-copy") {
    await navigator.clipboard.writeText(inferenceSetupCommands(record)[element.dataset.code]);
    notify("Host command copied.");
  }
  if (action === "inference-saved-use" && !chat.pending) {
    await refreshInference();
    if (epoch !== state.epoch) return;
    $("#detail-dialog").close();
    resetInferenceConversation(record.config.name);
  }
  if (action === "inference-saved-plan") {
    const plan = await post("/v1/inference/access-plan", record.config);
    if (epoch !== state.epoch) return;
    chat.accessPlan = plan;
    showDetail("Review AWS access", "NO RESOURCES CHANGED", `${button("Download access plan", "inference-plan-download")}${rawDetails(plan, "Proposed policies and review steps")}`);
  }
  if (action === "inference-saved-history") {
    const events = await api(`/v1/inference/setups/${record.id}/events`);
    if (epoch !== state.epoch) return;
    showDetail("Setup history", record.config.name, `${events.map(event => `<article class="method-note"><strong>${esc(event.action)}</strong><p>${esc(timestamp(event.at))} · ${esc(event.actor)}</p><p class="mono">${esc(event.detail.digest)}</p></article>`).join("")}${button("Back to setup", "inference-saved-open", `data-id="${esc(record.id)}"`)}<p class="hint">Latest 200 events. The CLI also exposes each saved configuration.</p>`);
  }
  if (action === "inference-saved-withdraw" && record.status === "draft") {
    $("#detail-dialog").close();
    openForm("Withdraw model setup", "This prevents approval of the saved version. No endpoint or cloud resource is removed.", [confirmation("Withdraw this saved setup")], "Withdraw setup", async () => {
      try {
        const result = await post(`/v1/inference/setups/${record.id}/withdraw`, {expected_digest: record.digest});
        if (epoch === state.epoch) showSavedInferenceSetup(result);
      } catch (error) {
        throw new Error(`${error.message} Reopen this setup to check its saved status before retrying.`);
      }
    }, {danger: true});
  }
}
