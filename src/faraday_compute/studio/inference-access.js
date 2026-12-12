"use strict";

function inferenceGrantModels(endpoints) {
  return endpoints.map(endpoint => ({endpoint: endpoint.config.name,
    digest: endpoint.digest, budget_digest: endpoint.budget.digest}));
}

function inferenceGrantDestination(endpoint) {
  const config = endpoint.config;
  return `<article class="inference-grant-model"><strong>${esc(config.name)}</strong><p>${esc(config.model)} · ${esc(config.model_revision)}</p><code>${esc(config.base_url)}</code><p>${esc(config.data_policy_ref)}</p>${inferenceCaptureDetails(config)}<p class="hint">${budgetMoney(endpoint.budget.config.reserve_per_request_usd)} reserved per request from ${esc(endpoint.budget.config.name)}.</p></article>`;
}

async function showInferenceApplications() {
  const page = state.page;
  const records = await api("/v1/inference/credentials");
  if (state.page !== page) return;
  state.selected = {type: "inference-applications"};
  const rows = records.items.map(record => `<tr><td><button class="row-button" data-action="inference-access-open" data-id="${esc(record.id)}">${esc(record.name)}</button><small>${esc(record.member_email || record.project)}</small></td><td>${badge(record.status)}<small>${record.models.map(model => esc(model.endpoint)).join(", ")}</small></td><td>${record.used} / ${record.max_requests}<small>${budgetMoney(record.available_usd)} available</small></td><td>${date(record.expires_at)}</td></tr>`).join("");
  showDetail("Model access", "INFERENCE", `<div class="button-row">${state.session?.method === "cloudflare_access" ? button("Add teammate", "inference-access-member") : ""}${button("Connect an application", "inference-access-create", "", "primary")}${button("Refresh", "inference-access-list", "", "text-button")}</div>${records.errors.map(error => `<p class="alert-box">A policy or accounting check failed for ${esc(short(error.id))}. ${button("Revoke access", "inference-access-revoke-damaged", `data-id="${esc(error.id)}"`, "text-button")}</p>`).join("")}${rows ? `<div class="table-wrap"><table><thead><tr><th>Name</th><th>Models</th><th>Allowance</th><th>Expires</th></tr></thead><tbody>${rows}</tbody></table></div>` : '<div class="empty-state"><h3>No access granted</h3><p>Choose who can use a model and set a limit.</p></div>'}<p class="hint">Inference credentials can call approved models and read their own request status. They cannot read the workspace, capture new traces, change budgets, train or deploy. Network access is configured separately.</p>`);
}

function newInferenceApplication(previous, member = false) {
  const endpoints = state.endpoints.filter(endpoint => endpoint.enabled && endpoint.budget?.can_dispatch);
  if (!endpoints.length) {
    showDetail("Prepare a model first", "APPLICATION ACCESS", `<p>Register an endpoint and attach an available shared budget before connecting an application.</p><div class="button-row">${button("Add endpoint", "inference-setup", "", "primary")}${button("Manage budgets", "inference-budgets")}</div>`);
    return;
  }
  const selected = previous?.models.map(model => model.endpoint) ||
    (inferenceEndpoint() ? [inferenceEndpoint().config.name] : []);
  const projects = [...new Set(endpoints.map(endpoint => endpoint.budget.config.project))];
  const requestId = crypto.randomUUID();
  openForm(member ? "Add teammate" : "Connect an application", "Choose models and limits. Review the destinations and recording policy before creating access.", [
    ...(member ? [{name: "member_email", type: "email", label: "Company sign-in email", required: true, maxLength: 254, hint: "This person must already be allowed through Cloudflare Access."}] : []),
    slugField("name", member ? "Access name" : "Application name", previous?.name || ""),
    {name: "project", label: "Project", options: projects, value: previous?.project || inferenceEndpoint()?.budget?.config.project || projects[0], required: true},
    {name: "models", label: "Approved models", type: "choices", options: endpoints.map(endpoint => ({value: endpoint.config.name, label: `${endpoint.config.name} · ${endpoint.budget.config.project}`})), value: selected, required: true},
    {name: "max_usd", label: "Allowance (USD)", type: "text", value: previous?.max_usd || "", required: true, pattern: "[0-9]+(\\.[0-9]{1,6})?", hint: "Holds and recorded charges count toward this allowance and the shared budget. This is not a provider billing cap."},
    {name: "approval_ref", label: "Data and spending approval", value: previous?.approval_ref || "", required: true, maxLength: 500, placeholder: "Approved service, data and model use"},
    {name: "expires_in_hours", label: "Expires after (hours)", type: "number", value: 24, min: 1, max: 720, required: true},
    ...[
      ["max_requests", "Maximum requests", 20, 10000],
      ["requests_per_minute", "Requests per minute", 10, 1000],
      ["max_concurrency", "Requests in flight", 1, 8],
      ["max_input_chars", "Input character limit", 16000, 128000],
      ["max_output_tokens", "Output token limit", 512, 8192],
    ].map(([name, label, value, max]) => ({name, label, type: "number", value: previous?.[name] ?? value, min: 1, max, required: true, advanced: true})),
  ], "Review access", async values => {
    const chosen = endpoints.filter(endpoint => values.models.includes(endpoint.config.name));
    if (!chosen.length || chosen.length > 8) throw new Error("Choose between one and eight models.");
    if (chosen.some(endpoint => endpoint.budget.config.project !== values.project))
      throw new Error("Choose models whose shared budget belongs to this project.");
    const body = {...values, request_id: requestId, models: inferenceGrantModels(chosen)};
    state.selected = {type: "inference-access-preview", body, endpoints: chosen, member};
    showDetail(member ? "Review teammate access" : "Review application access", "BEFORE CREATING ACCESS", `<p><strong>${esc(member ? values.member_email : values.name)}</strong> may send requests to the models below for project <strong>${esc(values.project)}</strong>.</p>${kv([["Application allowance", budgetMoney(values.max_usd)], ["Request limit", String(values.max_requests)], ["Rate / concurrency", `${values.requests_per_minute} per minute / ${values.max_concurrency} in flight`], ["Input / output limits", `${values.max_input_chars} characters / ${values.max_output_tokens} tokens`], ["Expires after", `${values.expires_in_hours} hours`], ["Approval", esc(values.approval_ref)]])}<div class="inference-grant-models">${chosen.map(inferenceGrantDestination).join("")}</div><p class="hint">The credential cannot change these destinations, recording policies or shared budgets. Failed or unknown requests retain their holds until an operator reviews them. Creating access sends no model request.</p><div class="button-row">${button(member ? "Grant chat access" : "Create credential", "inference-access-issue", "", "primary")}${button("Cancel", "inference-access-list")}</div>`);
  });
}

function inferenceApplicationCode(record, access = false) {
  const model = record.models[0].endpoint;
  const endpointLimit = state.endpoints.find(p => p.config.name === model)?.config.limits?.max_output_tokens || 128;
  return inferenceClientExamples(model, access, Math.min(record.max_output_tokens, endpointLimit));
}

function inferenceApplicationSetup(record, access = false) {
  const code = inferenceApplicationCode(record, access);
  return `<section class="inference-application-setup"><h3>Use it from your service</h3><ol><li>Save the credential in your secret manager as <code>FARADAY_INFERENCE_TOKEN</code>.</li><li>Check access from the service’s network. This does not call a model.</li><li>Send an approved request with a fresh UUID. Keep that ID if the connection is interrupted.</li></ol>${button("Company access headers: " + (access ? "on" : "off"), "inference-access-headers", `aria-pressed="${access}"`)}<p class="hint">${access ? 'Use only an already approved machine-access policy. Set <code>CF_ACCESS_CLIENT_ID</code> and <code>CF_ACCESS_CLIENT_SECRET</code> in the service environment.' : "Company browser sign-in does not authenticate a service. Enable these headers only for an approved machine-access route."} Keep credentials out of frontend code.</p><h4>Check access</h4><pre class="code">${esc(code.check)}</pre><div class="button-row">${button("Copy access check", "inference-access-copy", 'data-code="check"')}${button("Download Python example", "inference-access-download-python")}</div><details><summary>Call a model and check its outcome</summary><p>Each admitted call can incur provider charges. The example caps output at 128 tokens or the lower application limit. Save the JSON as <code>request.json</code> and replace the example text before sending.</p><pre class="code">${esc(code.body)}</pre>${button("Download request.json", "inference-access-download-body")}<pre class="code">${esc(code.call)}</pre>${button("Copy request command", "inference-access-copy", 'data-code="call"')}<p>After a timeout, check the original request. Reusing its ID cannot replay an answer; an existing ID returns 409. A new ID can incur another charge. Ask the operator to review a pending or unknown outcome.</p><pre class="code">${esc(code.status)}</pre>${button("Copy status check", "inference-access-copy", 'data-code="status"')}</details></section>`;
}

function showIssuedInferenceCredential(issued) {
  const {token, ...record} = issued;
  state.selected = {type: "inference-credential", record, access: false};
  showDetail("Save your application credential", "INFERENCE ACCESS", `<p>The secret is shown once. Store it before closing; the server keeps only its hash.</p><label>Inference credential<input id="inference-key-secret" type="password" readonly autocomplete="off" /></label>${button("Copy credential", "inference-access-copy-secret")}<p class="hint">Expires ${esc(timestamp(record.expires_at))}. ${record.max_requests} requests, up to ${budgetMoney(record.max_usd)} in holds and recorded charges.</p>${inferenceApplicationSetup(record)}<div class="button-row">${button("Back to applications", "inference-access-list")}</div>`);
  $("#inference-key-secret").value = token;
}

async function showInferenceCredential(id, access = false) {
  const record = await api(`/v1/inference/credentials/${id}`);
  state.selected = {type: "inference-credential", record, access};
  if (record.member_email) return showMemberAccess(record);
  showDetail(record.name, "INFERENCE ACCESS", `${badge(record.status)}${kv([["Project", esc(record.project)], ["Models", record.models.map(model => esc(model.endpoint)).join(", ")], ["Expires", esc(timestamp(record.expires_at))], ["Requests", `${record.used} / ${record.max_requests}`], ["Available allowance", budgetMoney(record.available_usd)], ["Held / recorded charges", `${budgetMoney(record.held_usd)} / ${budgetMoney(record.recorded_charges_usd)}`], ["Approval", esc(record.approval_ref)]])}<div class="button-row">${button("Create replacement", "inference-access-replace")}${["active", "exhausted"].includes(record.status) ? button("Revoke access", "inference-access-revoke", "", "text-button") : ""}${button("Back to applications", "inference-access-list", "", "text-button")}</div><p class="hint">Test a replacement before revoking the old credential. Revocation stops new admissions; an already admitted request can finish and retain its charge.</p>${inferenceApplicationSetup(record, access)}${rawDetails(record.contracts, "Approved destinations and recording")}${rawDetails(record.events, "Access history")}`);
}

function showMemberAccess(record) {
  state.selected = {type: "inference-member", record};
  showDetail(record.member_email, "CHAT ACCESS", `${badge(record.status)}${kv([
    ["Project", esc(record.project)], ["Models", record.models.map(model => esc(model.endpoint)).join(", ")],
    ["Requests", `${record.used} / ${record.max_requests}`], ["Available", budgetMoney(record.available_usd)],
    ["Expires", esc(timestamp(record.expires_at))], ["Approval", esc(record.approval_ref)],
  ])}<p>Use company sign-in at <code>${esc(location.origin)}/studio/</code>. No email was sent.</p><div class="button-row">${["active", "exhausted"].includes(record.status) ? button("Revoke access", "inference-access-revoke") : ""}${button("Back to access", "inference-access-list")}</div>${rawDetails(record.contracts, "Destinations and recording")}${rawDetails(record.events, "Access history")}`);
}

async function inferenceAccessAction(action, buttonElement) {
  if (action === "inference-access-member") newInferenceApplication(null, true);
  if (action === "inference-access-list") await showInferenceApplications();
  if (action === "inference-access-create") newInferenceApplication();
  if (action === "inference-access-open") await showInferenceCredential(buttonElement.dataset.id);
  if (action === "inference-access-replace") newInferenceApplication(state.selected.record);
  if (action === "inference-access-issue") {
    if (state.selected?.type !== "inference-access-preview") return;
    const {member, body} = state.selected;
    const issued = await api(member ? "/v1/inference/credentials/members" : "/v1/inference/credentials", {method: "POST", body: JSON.stringify(body)});
    if (member) return showMemberAccess(issued);
    showIssuedInferenceCredential(issued);
  }
  if (action === "inference-access-headers") {
    // Preserve the one-time secret while only replacing its setup instructions.
    inferenceApplicationCode(state.selected.record, !state.selected.access);
    state.selected.access = !state.selected.access;
    $(".inference-application-setup").outerHTML = inferenceApplicationSetup(state.selected.record, state.selected.access);
  }
  if (action === "inference-access-copy-secret") {
    const input = $("#inference-key-secret");
    if (!input?.value) throw new Error("The secret is no longer available. Create a replacement.");
    await navigator.clipboard.writeText(input.value);
    notify("Credential copied. Store it in your service's secret manager.");
  }
  if (action === "inference-access-download-python") {
    saveBlob(new Blob([inferenceApplicationCode(state.selected.record, state.selected.access).python], {type: "text/plain"}), "faraday_inference.py");
  }
  if (action === "inference-access-download-body") {
    saveBlob(new Blob([inferenceApplicationCode(state.selected.record).body + "\n"], {type: "application/json"}), "request.json");
  }
  if (action === "inference-access-copy") {
    const code = inferenceApplicationCode(state.selected.record, state.selected.access)[buttonElement.dataset.code];
    if (code) await navigator.clipboard.writeText(code);
    notify("Example copied. It contains no credential secret.");
  }
  if (["inference-access-revoke", "inference-access-revoke-damaged"].includes(action)) {
    const id = buttonElement.dataset.id || state.selected.record.id;
    openForm("Revoke access", "New requests will be denied. Already admitted requests can finish; their holds and recorded charges remain.", [], "Revoke access", async () => {
      await api(`/v1/inference/credentials/${id}/revoke`, {method: "POST"});
      await showInferenceApplications();
    }, {danger: true});
  }
}
