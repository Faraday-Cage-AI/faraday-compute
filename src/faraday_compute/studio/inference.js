"use strict";
// Loaded before studio.js. Conversations and setup drafts stay in this tab's memory.
function newInferenceState() {
  return {
    model: "",
    messages: [],
    draft: "",
    pending: false,
    error: "",
    requestId: "",
    sample: false,
    configuration: null,
    setupDraft: null,
  };
}
function inferenceEndpoint() {
  const chat = state.inference;
  if (!chat.model && state.endpoints.length)
    chat.model = (
      state.endpoints.find((e) => e.enabled && e.credential_configured) ||
      state.endpoints[0]
    ).config.name;
  return state.endpoints.find((e) => e.config.name === chat.model);
}
function inferenceCost(value) {
  return value == null ? "Unknown" : `$${value.toFixed(6)}`;
}
function inferenceMetrics(record) {
  return `<div class="inference-metrics"><span>${record.elapsed_ms == null ? "Time unknown" : `${(record.elapsed_ms / 1000).toFixed(2)} s`}</span><span>${record.usage == null ? "Usage unknown" : `${record.usage.prompt_tokens} in · ${record.usage.completion_tokens} out`}</span><span>Token estimate ${inferenceCost(record.estimated_token_cost_usd)}</span></div>`;
}
function inferenceMessage(message) {
  return `<article class="chat-message ${message.role}"><div class="chat-author">${message.role === "user" ? "You" : "Model"}</div><div class="chat-text">${esc(message.content)}</div>${message.record ? inferenceMetrics(message.record) : ""}${message.record?.finish_reason === "length" ? '<p class="hint">Output reached the token limit and may be incomplete.</p>' : ""}</article>`;
}
function inferenceBlocked(endpoint) {
  if (!endpoint) return "Add an endpoint to send your first request.";
  if (!endpoint.enabled)
    return "This endpoint is disabled. Ask the operator to enable it.";
  if (!endpoint.credential_configured)
    return `Set ${endpoint.config.api_key_env} on the operator host and restart the server.`;
  if (!endpoint.requests_remaining)
    return "Request allowance reached. Review usage with the operator.";
  if (endpoint.pending >= endpoint.config.limits.max_concurrency)
    return "A request is still in flight. Refresh to check its status.";
  return "";
}
function inferencePage() {
  const chat = state.inference,
    endpoint = inferenceEndpoint(),
    blocked = inferenceBlocked(endpoint);
  const config = endpoint?.config;
  const selector = `<label class="inference-selector">Model<select id="inference-model" ${chat.pending ? "disabled" : ""}><option value="" ${endpoint ? "disabled" : "selected"}>Choose an endpoint</option>${state.endpoints.map((e) => `<option value="${esc(e.config.name)}" ${e.config.name === chat.model ? "selected" : ""}>${esc(e.config.name)}${e.enabled ? "" : " · Disabled"}</option>`).join("")}</select></label>`;
  const welcome = `<div class="chat-welcome"><span class="chat-mark">${icon("inference")}</span><h2>${endpoint ? "What do you want to try?" : "Your model. One place to use it."}</h2><p>${endpoint ? "Send a prompt, refine the answer, then use the same endpoint in your application." : "Start with Amazon Bedrock or a model endpoint in your AWS VPC."}</p><div class="button-row">${endpoint ? button("Summarize a work order", "inference-prompt", 'data-prompt="work"') + button("Explain a function", "inference-prompt", 'data-prompt="code"') : button("Add endpoint", "inference-setup", "", "primary") + button("See a sample", "inference-sample")}</div></div>`;
  const sample = `<div class="sample-note">${badge("Simulated", "purple")} Fixed text preview. No model was called.</div>${inferenceMessage({ role: "user", content: "Summarize this work order: Replace the worn belt on line 2. Parts arrive Friday. Keep the line stopped until maintenance clears it." })}${inferenceMessage({ role: "assistant", content: "Line 2 is stopped pending a belt replacement. Parts arrive Friday. Maintenance must clear the line before it restarts." })}<div class="panel-body">${button("Use an endpoint", "inference-new", "", "primary")}</div>`;
  const composer = `<form id="inference-form" class="chat-composer"><label for="inference-prompt" class="sr-only">Message</label><textarea id="inference-prompt" name="prompt" rows="3" required maxlength="${config?.limits.max_input_chars || 16000}" placeholder="Write a message…" ${chat.pending || !endpoint ? "disabled" : ""}>${esc(chat.draft)}</textarea><div class="composer-bottom"><span class="hint">${chat.pending ? "Waiting for the endpoint…" : "⌘ / Ctrl + Enter to send"}</span><button class="primary" type="submit" ${chat.pending || blocked ? "disabled" : ""}>${chat.pending ? "Sending…" : `Send ${icon("arrow")}`}</button></div>${blocked ? `<p class="hint">${esc(blocked)}</p>` : ""}</form>`;
  const error = chat.error
    ? `<div class="inference-error" role="alert"><strong>Request needs attention</strong><p>${esc(chat.error)}</p>${chat.requestId ? `<span class="mono">${esc(chat.requestId)}</span><div>${button("Check request", "inference-check", "", "text-button")}</div>` : ""}</div>`
    : "";
  const controls = config
    ? `<div class="endpoint-status">${badge(endpoint.enabled ? "Enabled" : "Disabled", endpoint.enabled ? "good" : "")}${badge(endpoint.credential_configured ? "Key configured" : "Key missing", endpoint.credential_configured ? "" : "warn")}</div><p class="hint">Configuration only. Availability is checked when you send.</p><div class="endpoint-details"><span class="eyebrow">Destination</span><strong>${esc(config.model)}</strong><code>${esc(config.base_url)}</code><small>Revision: ${esc(config.model_revision)}</small></div><div class="request-allowance"><strong>${endpoint.requests_remaining}</strong><span>requests left <small>of ${config.limits.max_requests} total</small></span></div><dl class="inference-limits"><dt>Output ceiling</dt><dd>${config.limits.max_output_tokens.toLocaleString()} tokens</dd><dt>Conversation limit</dt><dd>${config.limits.max_input_chars.toLocaleString()} characters</dd><dt>In flight</dt><dd>${endpoint.pending} / ${config.limits.max_concurrency}</dd></dl><div class="endpoint-details"><span class="eyebrow">Data permission</span><p>${esc(config.data_policy_ref)}</p></div><p class="hint">${config.pricing ? `Token estimate uses operator rates reviewed ${esc(config.pricing.reviewed_on)}. Source: ${esc(config.pricing.source)}. Other charges may apply.` : "No token prices configured. Cost stays unknown."}</p><p class="hint">Failed requests count. Request limits do not enforce a provider dollar budget.</p>`
    : `<ol class="inference-steps"><li><strong>Choose your endpoint</strong><span>Amazon Bedrock first. Your private AWS endpoint when ready.</span></li><li><strong>Set a request allowance</strong><span>Start small. Review usage as you go.</span></li><li><strong>Register once, use anywhere</strong><span>Studio, CLI and API share the same limits.</span></li></ol>`;
  const rows = state.inferenceRequests
    .filter((r) => !config || r.endpoint === config.name)
    .slice(0, 10);
  return (
    heading(
      "Inference",
      "Talk to your model. See what each request uses.",
      button("API & CLI", "inference-code") +
        button("Add endpoint", "inference-setup", "", "primary"),
    ) +
    `<div class="inference-layout"><section class="panel chat-panel" aria-label="Conversation"><div class="chat-toolbar">${selector}${button("New chat", "inference-new", chat.pending ? "disabled" : "", "text-button")}</div><div class="chat-scroll" aria-live="polite" aria-busy="${chat.pending}">${chat.sample ? sample : chat.messages.length ? chat.messages.map(inferenceMessage).join("") : welcome}${chat.pending ? `<article class="chat-message user"><div class="chat-author">You</div><div class="chat-text">${esc(chat.draft)}</div></article><p class="chat-wait" role="status">Waiting for the model. This request will not be retried automatically.</p>` : ""}</div>${error}${chat.sample ? "" : composer}<p class="chat-privacy">Conversation stays in this tab and is sent to the selected endpoint. Reload or disconnect to clear it. Faraday saves request metadata; the provider’s retention rules still apply.</p></section><aside class="panel endpoint-panel"><div class="panel-head"><h3>${config ? "Endpoint details" : "Start with a model"}</h3></div><div class="panel-body">${controls}</div></aside></div>` +
    panel(
      "Recent requests",
      rows.length
        ? `<div class="table-wrap"><table><thead><tr><th>Request</th><th>Status</th><th>Time</th><th>Tokens</th><th>Est. token cost</th></tr></thead><tbody>${rows.map((r) => `<tr><td><button class="row-button mono" data-action="inference-record" data-id="${r.id}">${short(r.id)}</button><small>${esc(r.endpoint)}</small></td><td>${badge(r.status)}</td><td>${r.elapsed_ms == null ? "Unknown" : `${(r.elapsed_ms / 1000).toFixed(2)} s`}</td><td>${r.usage?.total_tokens ?? "Unknown"}</td><td>${inferenceCost(r.estimated_token_cost_usd)}</td></tr>`).join("")}</tbody></table></div>`
        : '<div class="panel-body"><p class="muted">No requests yet. Only metadata appears here. Prompt and answer text are not saved.</p></div>',
      button("Refresh", "inference-refresh", "", "text-button"),
    ) +
    '<p class="inline-note">Latest 10 matching records from the last 50 requests. Text responses only; streaming and tool calls are not supported yet.</p>'
  );
}
async function refreshInference() {
  const epoch = state.epoch;
  const [endpoints, inferenceRequests] = await Promise.all([
    api("/v1/inference/endpoints"),
    api("/v1/inference/requests"),
  ]);
  if (epoch === state.epoch)
    Object.assign(state, { endpoints, inferenceRequests });
}
function resetInferenceConversation(model = state.inference.model) {
  if (state.inference.pending) return;
  Object.assign(state.inference, {
    model,
    messages: [],
    draft: "",
    error: "",
    requestId: "",
    sample: false,
  });
  render();
}
function showInferenceSample() {
  if (state.inference.pending) return;
  resetInferenceConversation();
  state.inference.sample = true;
  render();
}
async function sendInference(event) {
  event.preventDefault();
  if (!requireConnection() || state.inference.pending) return;
  const chat = state.inference,
    endpoint = inferenceEndpoint(),
    epoch = state.epoch;
  const blocked = inferenceBlocked(endpoint);
  if (blocked) {
    notify(blocked, true);
    return;
  }
  const content = chat.draft;
  if (!content.trim()) return;
  const messages = [
    ...chat.messages.map(({ role, content }) => ({ role, content })),
    { role: "user", content },
  ];
  if (
    messages.length > 20 ||
    messages.reduce((n, m) => n + [...m.content].length, 0) >
      endpoint.config.limits.max_input_chars
  ) {
    chat.error =
      "This conversation has reached its limit. Start a new chat or shorten the message.";
    render();
    return;
  }
  chat.pending = true;
  chat.error = "";
  chat.requestId = crypto.randomUUID();
  render();
  try {
    const result = await api("/v1/chat/completions", {
      method: "POST",
      headers: { "Idempotency-Key": chat.requestId },
      timeoutMs: (endpoint.config.limits.timeout_seconds + 5) * 1000,
      body: JSON.stringify({ model: chat.model, messages }),
    });
    if (epoch !== state.epoch) return;
    chat.messages.push(
      { role: "user", content },
      { ...result.choices[0].message, record: result.faraday },
    );
    chat.draft = "";
  } catch (error) {
    if (epoch !== state.epoch) return;
    chat.error = error.message;
  } finally {
    if (epoch === state.epoch) {
      chat.pending = false;
      try {
        await refreshInference();
      } catch {
        chat.error ||=
          "Response received, but usage could not refresh. Check recent requests before sending again.";
      }
      if (epoch === state.epoch) {
        render();
        const scroll = $(".chat-scroll");
        if (scroll) scroll.scrollTop = scroll.scrollHeight;
        $("#inference-prompt")?.focus({ preventScroll: true });
      }
    }
  }
}
function inferenceCode() {
  const model = inferenceEndpoint()?.config.name || "my-model";
  const body = json({
    model,
    messages: [{ role: "user", content: "Summarize this work order." }],
  });
  showDetail(
    "Use it in your application",
    "Text inference",
    `<p>Use the same registered model name and instance token from your application. No provider key is needed in the browser or client.</p><h3>HTTP</h3><pre class="code">${esc(`curl ${location.origin}/v1/chat/completions \\\n  -H "Authorization: Bearer $FARADAY_API_TOKEN" \\\n  -H "Content-Type: application/json" \\\n  --data '${body}'`)}</pre><h3>CLI</h3><pre class="code">${esc(`uv run faraday inference ask ${model} --input-file prompt.txt --dry-run\nuv run faraday inference ask ${model} --input-file prompt.txt\nuv run faraday inference requests`)}</pre><p class="inline-note">Each call can consume provider credits. This trusted-operator API supports text messages and optional max_tokens. Use a fresh UUID in Idempotency-Key to prevent duplicate dispatches; repeated IDs return 409. No automatic retries. Use TLS and an access boundary before remote use.</p>`,
  );
}
async function inferenceAction(action, element) {
  if (action === "inference-new") resetInferenceConversation();
  if (action === "inference-refresh") {
    await refreshInference();
    render();
  }
  if (action === "inference-code") inferenceCode();
  if (action === "inference-setup") await inferenceSetup();
  if (action === "inference-prompt") {
    state.inference.draft =
      element.dataset.prompt === "work"
        ? "Summarize this work order: Replace the worn belt on line 2. Parts arrive Friday. Keep the line stopped until maintenance clears it."
        : "Explain this Python function and suggest one edge case to test:\n\ndef reorder_needed(on_hand, reserved, reorder_point):\n    return on_hand - reserved < reorder_point\n";
    render();
    $("#inference-prompt")?.focus();
  }
  if (action === "inference-record" || action === "inference-check") {
    const id =
      action === "inference-check"
        ? state.inference.requestId
        : element.dataset.id;
    const record = await api(`/v1/inference/requests/${id}`);
    showDetail(
      `Request ${short(id)}`,
      "Metadata only",
      `${badge(record.status)}${inferenceMetrics(record)}<p>Conversation text is not stored. A completed record cannot replay a lost answer. Pending calls need operator review if the runner has stopped.</p>${rawDetails(record, "Request metadata")}`,
    );
  }
  if (action === "inference-download" && state.inference.configuration)
    saveBlob(
      new Blob([json(state.inference.configuration) + "\n"], {
        type: "application/json",
      }),
      "endpoint.json",
    );
}
async function inferenceSetup() {
  const catalog = await api("/v1/providers");
  $("#detail-dialog").close();
  state.inference.configuration = null;
  const fields = [
    {
      name: "provider",
      label: "Provider",
      required: true,
      value: "bedrock",
      options: catalog.providers
        .filter((p) => ["bedrock", "custom"].includes(p.id))
        .map((p) => ({
          value: p.id,
          label: p.id === "custom" ? "Private endpoint on AWS" : p.name,
        })),
    },
    slugField("name", "Endpoint name", "my-model"),
    {
      name: "model",
      label: "Model ID",
      required: true,
      maxLength: 200,
      hint: "The exact model ID accepted by your endpoint.",
    },
    {
      name: "model_revision",
      label: "Model revision",
      required: true,
      maxLength: 200,
      hint: "Record the deployed version. This label does not pin a changing provider alias.",
    },
    {
      name: "base_url",
      label: "Base URL",
      type: "url",
      required: true,
      placeholder: "https://model.example.com/v1",
      maxLength: 2000,
    },
    {
      name: "api_key_env",
      label: "Credential variable name",
      required: true,
      value: "PRIVATE_MODEL_API_KEY",
      pattern: "[A-Z][A-Z0-9_]{0,100}",
      hint: "A variable name only. Set the actual key on the operator host.",
    },
    {
      name: "region",
      label: "AWS region",
      required: true,
      hint: "Choose the region approved for your data. Model access must be enabled in your AWS account.",
      placeholder: "us-east-1",
      maxLength: 40,
    },
    {
      name: "data_policy_ref",
      label: "Data permission reference",
      required: true,
      maxLength: 1000,
      placeholder: "Internal approval or provider data agreement",
      hint: "Confirm what data may be sent to this destination.",
    },
    {
      name: "limits.max_requests",
      label: "Total request allowance",
      type: "number",
      value: 20,
      min: 1,
      max: 10000,
      required: true,
      hint: "Includes failed attempts. Enabling again does not reset this count.",
    },
    {
      name: "limits.max_output_tokens",
      label: "Max output tokens",
      type: "number",
      value: 512,
      min: 1,
      max: 8192,
      required: true,
    },
    {
      name: "limits.max_input_chars",
      label: "Max conversation characters",
      type: "number",
      value: 16000,
      min: 1,
      max: 128000,
      required: true,
      advanced: true,
    },
    {
      name: "limits.max_concurrency",
      label: "Requests in flight",
      type: "number",
      value: 1,
      min: 1,
      max: 8,
      required: true,
      advanced: true,
    },
    {
      name: "limits.timeout_seconds",
      label: "Socket timeout in seconds",
      type: "number",
      value: 30,
      min: 1,
      max: 120,
      required: true,
      advanced: true,
    },
    {
      name: "completion_limit_parameter",
      label: "Token limit parameter",
      value: "",
      options: [
        { value: "", label: "Provider default" },
        "max_tokens",
        "max_completion_tokens",
      ],
      advanced: true,
    },
    {
      name: "sampling",
      label: "Sampling",
      value: "zero",
      required: true,
      options: [
        { value: "zero", label: "Temperature 0" },
        { value: "default", label: "Omit temperature" },
      ],
      advanced: true,
    },
    {
      name: "pricing.input_usd_per_million",
      label: "Input USD per million tokens",
      type: "number",
      min: 0,
      max: 10000,
      step: "any",
      advanced: true,
    },
    {
      name: "pricing.output_usd_per_million",
      label: "Output USD per million tokens",
      type: "number",
      min: 0,
      max: 10000,
      step: "any",
      advanced: true,
    },
    {
      name: "pricing.reviewed_on",
      label: "Prices reviewed on",
      type: "date",
      advanced: true,
    },
    {
      name: "pricing.source",
      label: "Price source",
      maxLength: 1000,
      advanced: true,
      hint: "Fill all four price fields for token estimates. Otherwise cost stays unknown.",
    },
  ];
  for (const f of fields)
    if (Object.hasOwn(state.inference.setupDraft || {}, f.name))
      f.value = state.inference.setupDraft[f.name];
  openForm(
    "Add an inference endpoint",
    "Choose a destination and limits. Review the file, then register it on the operator host. This step makes no model requests.",
    fields,
    "Review endpoint",
    async (v) => {
      const setup = {
        limits: {},
        temperature: v.sampling === "zero" ? 0 : null,
      };
      for (const [key, value] of Object.entries(v)) {
        if (key.startsWith("limits.")) setup.limits[key.slice(7)] = value;
        else if (key.startsWith("pricing."))
          (setup.pricing ||= {})[key.slice(8)] = value;
        else if (key !== "sampling") setup[key] = value;
      }
      const config = await post("/v1/inference/configuration", setup);
      state.inference.configuration = config;
      showDetail(
        "Register your endpoint",
        "One-time host setup",
        `<p>Download the reviewed file and run this command on the same host and data directory as Studio.</p><pre class="code">uv run faraday inference register endpoint.json</pre>${kv(
          [
            ["Endpoint", esc(config.name)],
            ["Destination", esc(config.base_url)],
            ["Model", esc(config.model)],
            ["Request allowance", config.limits.max_requests],
            ["Output ceiling", `${config.limits.max_output_tokens} tokens`],
            ["Data permission", esc(config.data_policy_ref)],
          ],
        )}<p>Set <code>${esc(config.api_key_env)}</code> in the server environment through your secret manager, then restart Studio. Refresh the Inference page to load the endpoint.</p><div class="button-row">${button("Download endpoint.json", "inference-download", "", "primary")}${button("Edit choices", "inference-setup")}</div><p class="inline-note">Registration does not call the model. Names and destinations cannot be overwritten. Review prices and provider retention before sending data.</p>${rawDetails(config, "Endpoint JSON")}`,
      );
    },
  );
  $("#action-form").dataset.inferenceSetup = "true";
  updateInferenceFields();
}
function updateInferenceFields() {
  const form = $("#action-form");
  if (form.dataset.inferenceSetup !== "true") return;
  const provider = form.elements.provider.value;
  for (const name of ["base_url", "api_key_env", "region"]) {
    const field = form.elements.namedItem(name);
    field.disabled =
      name === "region" ? provider !== "bedrock" : provider !== "custom";
    field.closest("label").hidden = field.disabled;
  }
}
document.addEventListener("input", (event) => {
  if (event.target.id === "inference-prompt")
    state.inference.draft = event.target.value;
  if (event.target.closest("#action-form")?.dataset.inferenceSetup === "true")
    state.inference.setupDraft = Object.fromEntries(
      [...$("#action-form").querySelectorAll("input[name],select[name]")].map(
        (input) => [input.name, input.value],
      ),
    );
});
document.addEventListener("change", (event) => {
  if (event.target.id === "inference-model")
    resetInferenceConversation(event.target.value);
  if (event.target.closest("#action-form")?.dataset.inferenceSetup === "true")
    updateInferenceFields();
});
document.addEventListener("submit", (event) => {
  if (event.target.id === "inference-form") sendInference(event);
});
document.addEventListener("keydown", (event) => {
  if (
    event.target.id === "inference-prompt" &&
    event.key === "Enter" &&
    (event.metaKey || event.ctrlKey)
  ) {
    event.preventDefault();
    $("#inference-form").requestSubmit();
  }
});
