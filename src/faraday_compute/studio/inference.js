"use strict";
// Loaded before studio.js. Conversation text and unsaved choices stay in this tab.
function newInferenceState() {
  return {
    view: "models",
    catalogQuery: "",
    model: "",
    messages: [],
    draft: "",
    pending: false,
    usagePending: false,
    usageError: "",
    readVersion: 0,
    stream: true,
    controller: null,
    partial: null,
    interrupted: null,
    stopRequested: false,
    error: "",
    requestId: "",
    sample: false,
    configuration: null,
    setupDraft: null,
    setupEditing: null,
    setupSave: null,
    setupRecord: null,
    readiness: {},
    checkingAws: "",
    accessPlan: null,
    aliasRecord: null,
    aliasDraft: null,
    aliasSaving: false,
    aliasHistory: [],
  };
}
function inferenceEndpoint() {
  const chat = state.inference;
  if (!chat.model && state.endpoints.length)
    chat.model = (
      state.endpoints.find(
        (e) => e.enabled && (e.credential_configured || e.config.aws),
      ) || state.endpoints[0]
    ).config.name;
  const alias = state.inferenceAliases?.items.find(a => a.name === chat.model);
  if (alias) {
    const target = alias.target || state.endpoints.find(e => e.config.name === alias.endpoint);
    return target ? {...target, alias} : undefined;
  }
  return state.endpoints.find((e) => e.config.name === chat.model);
}
function inferenceCost(value) {
  return value == null ? "Unknown" : `$${value.toFixed(6)}`;
}
function inferenceMetrics(record) {
  return `<div class="inference-metrics">${record.streaming ? `<span>${record.time_to_first_token_ms == null ? "First text unknown" : `First text ${(record.time_to_first_token_ms / 1000).toFixed(2)} s`}</span>` : ""}<span>${record.elapsed_ms == null ? "Time unknown" : `${(record.elapsed_ms / 1000).toFixed(2)} s total`}</span><span>${record.usage == null ? "Usage unknown" : `${record.usage.prompt_tokens} in · ${record.usage.completion_tokens} out`}</span><span>Token estimate ${inferenceCost(record.estimated_token_cost_usd)}</span></div>`;
}
function inferenceMessage(message) {
  return `<article class="chat-message ${message.role}"><div class="chat-author">${message.role === "user" ? "You" : "Model"}</div><div class="chat-text">${esc(message.content)}</div>${message.record ? inferenceMetrics(message.record) : ""}${message.record?.finish_reason === "length" ? '<p class="hint">Output reached the token limit and may be incomplete.</p>' : ""}</article>`;
}
function inferenceCaptureDetails(config) {
  const capture = config.trace;
  const consent = capture?.consent;
  const description = consent
    ? `Selected content: ${esc(consent.fields.join(", "))}. Kept for ${consent.retention_days} ${consent.retention_days === 1 ? "day" : "days"}.`
    : capture
      ? "Metadata only, kept for seven days."
      : "Off. Request accounting still records metadata.";
  return `<div class="endpoint-details"><span class="eyebrow">Trace capture</span><p>${description}</p>${consent ? `<small>Permission: ${esc(consent.policy.rights_ref)} · ${esc(consent.policy.approved_by)}</small>` : ""}</div>`;
}
function inferenceKeyProvider(endpoint) {
  if (!endpoint || endpoint.alias || endpoint.config.aws || globalThis.isSecureContext !== true) return "";
  const {provider, base_url} = endpoint.config;
  if (provider === "openai" && base_url === "https://api.openai.com/v1") return "OpenAI";
  if (provider === "anthropic" && base_url === "https://api.anthropic.com/v1") return "Anthropic";
  return "";
}
function inferenceKeyField(endpoint) {
  const provider = inferenceKeyProvider(endpoint);
  if (!provider || state.inference.pending || state.inference.stream) return "";
  const needed = endpoint.credential_configured === false;
  return `<details class="provider-key" ${needed ? "open" : ""}><summary>${needed ? provider + " key required" : "Use your own " + provider + " key"}</summary>
    <label>API key<input type="password" id="inference-private-key" autocomplete="off" autocapitalize="none" spellcheck="false" maxlength="1024" ${needed ? "required" : ""}></label>
    <small>Sent through this workspace to ${provider} for one reply. Billed to your provider account. Faraday doesn’t save the key.</small></details>`;
}
function inferenceBlocked(endpoint) {
  if (!endpoint) return state.inferenceAliases?.items.find(a => a.name === state.inference.model)?.blocker || "Add an endpoint to send your first request.";
  if (endpoint.alias?.blocker) return endpoint.alias.blocker;
  if (state.inference.interrupted && !state.inference.interrupted.reviewed)
    return "Check the interrupted request before starting a new attempt.";
  if (state.inference.usagePending) return "Updating usage before the next request…";
  if (state.inference.usageError) return state.inference.usageError;
  if (!endpoint.enabled)
    return "This endpoint is disabled. Ask the operator to enable it.";
  if (endpoint.credential_configured === false && !inferenceKeyProvider(endpoint))
    return `Set ${endpoint.config.api_key_env} on the operator host and restart the server.`;
  if (!endpoint.budget) return "Set up a budget before sending a request.";
  if (!endpoint.budget.enabled)
    return "This budget is paused. Review charges before resuming.";
  const budget = endpoint.budget;
  const canWait = !state.inference.stream && budget.pending >= budget.config?.max_concurrency &&
    Number(budget.available_usd) >= Number(budget.config?.reserve_per_request_usd);
  if (!budget.can_dispatch && !canWait)
    return "Budget unavailable. Review held funds and shared requests in flight.";
  if (!endpoint.requests_remaining)
    return "Request allowance reached. Review usage with the operator.";
  if (state.inference.stream && endpoint.pending >= endpoint.config.limits.max_concurrency)
    return "A request is still in flight. Refresh to check its status.";
  if (
    endpoint.config.aws &&
    !state.inference.readiness[endpoint.config.name]?.ready_for_smoke_test
  )
    return "Check the AWS connection and resolve any blocked checks before sending.";
  return "";
}
function awsReadinessCard(endpoint) {
  if (!endpoint?.config.aws) return "";
  const aws = endpoint.config.aws,
    result = state.inference.readiness[endpoint.config.name],
    checking = state.inference.checkingAws === endpoint.config.name;
  const labels = {
    configured: "Configured",
    reachable: "Runtime reachable",
    privately_verified: "Private route verified",
  };
  const steps = result
    ? [
        ["Identity", result.identity],
        ["Model access", result.model_access],
        ["Network route", result.route],
      ]
        .map(
          ([label, step]) =>
            `<li><div><strong>${label}</strong>${badge(step.status.replaceAll("_", " "), step.status === "blocked" ? "warn" : "")}</div>${step.message ? `<p>${esc(step.message)}</p>` : ""}</li>`,
        )
        .join("")
    : "";
  return `<section class="aws-readiness" aria-label="AWS connection"><div class="aws-readiness-title"><div><h4>AWS connection ${badge(result ? labels[result.state] : "Not checked", result?.state === "privately_verified" ? "good" : "")}</h4><p class="hint">${esc(endpoint.config.name)} · ${esc(aws.account_id)} · ${esc(aws.region)} · ${aws.private_route ? "Private VPC endpoint required" : "Regional endpoint; private route not required"}</p></div><div class="button-row">${button(checking ? "Checking AWS…" : "Check AWS connection", "inference-aws-check", state.inference.checkingAws ? "disabled" : "")}${button("Access plan", "inference-aws-plan", "", "text-button")}</div></div>${steps ? `<ul class="aws-checks">${steps}</ul>` : '<p class="hint">Check identity, model access and the network route. No prompt is sent.</p>'}${result ? `<details><summary>Connection details · ${esc(new Date(result.checked_at).toLocaleTimeString())}</summary><p class="hint">A point-in-time check from this server. No prompt sent. Effective invoke permission and model API support still need a bounded smoke test. ${aws.service === "sagemaker" ? "This connection uses your reviewed hosted model. GPU hosting charges are separate." : "PrivateLink keeps the network route private; Bedrock still manages the weights."}</p><pre class="code">${esc(json(result))}</pre></details>` : ""}</section>`;
}
function inferencePage() {
  return inferenceNavigation() + (state.inference.view === "models" ? inferenceCatalogPage() : inferencePlayground());
}
function inferencePlayground() {
  const chat = state.inference,
    endpoint = inferenceEndpoint(),
    blocked = inferenceBlocked(endpoint);
  const config = endpoint?.config;
  const supportsStreaming = !(inferenceKeyProvider(endpoint) && endpoint.credential_configured === false) && config?.aws?.service !== "sagemaker" && config?.aws?.bedrock_api !== "converse";
  if (!supportsStreaming && !chat.pending) chat.stream = false;
  const selector = `<label class="inference-selector">Model<select id="inference-model" ${chat.pending ? "disabled" : ""}><option value="" ${chat.model ? "disabled" : "selected"}>Choose a model</option>${inferenceModelOptions()}</select></label>`;
  const welcome = `<div class="chat-welcome"><span class="chat-mark">${icon("inference")}</span><h2>${endpoint ? "Try a prompt" : "Connect a model"}</h2>${endpoint ? "" : "<p>Add a Bedrock model or an existing endpoint.</p>"}<div class="button-row">${endpoint ? button("Summarize a work order", "inference-prompt", 'data-prompt="work"') + button("Explain a function", "inference-prompt", 'data-prompt="code"') : button("Add endpoint", "inference-setup", "", "primary") + button("See a sample", "inference-sample")}</div></div>`;
  const sample = `<div class="sample-note">${badge("Simulated", "purple")} Fixed text preview. No model was called.</div>${inferenceMessage({ role: "user", content: "Summarize this work order: Replace the worn belt on line 2. Parts arrive Friday. Keep the line stopped until maintenance clears it." })}${inferenceMessage({ role: "assistant", content: "Line 2 is stopped pending a belt replacement. Parts arrive Friday. Maintenance must clear the line before it restarts." })}<div class="panel-body">${button("Use an endpoint", "inference-new", "", "primary")}</div>`;
  const composer = `<form id="inference-form" class="chat-composer" autocomplete="off">${inferenceKeyField(endpoint)}<label for="inference-prompt" class="sr-only">Message</label><textarea id="inference-prompt" name="prompt" rows="3" required maxlength="${config?.limits.max_input_chars || 16000}" placeholder="Write a message…" ${chat.pending || !endpoint ? "disabled" : ""}>${esc(chat.draft)}</textarea><div class="composer-bottom"><span class="hint">${chat.pending ? "No automatic retries" : "⌘ / Ctrl + Enter to send"}</span>${chat.pending && chat.stream ? button("Stop stream", "inference-stop", `type="button" ${chat.stopRequested ? "disabled" : ""}`, "secondary") : `<button class="primary" type="submit" ${chat.pending || blocked ? "disabled" : ""}>${chat.pending ? "Sending…" : `${chat.interrupted?.reviewed ? "Send new request" : "Send"} ${icon("arrow")}`}</button>`}</div>${blocked ? `<p class="hint" role="status">${esc(blocked)}</p>` : ""}${chat.usageError ? button("Refresh usage", "inference-refresh", `type="button" ${chat.usagePending ? "disabled" : ""}`, "text-button") : ""}</form>`;
  const interrupted = chat.interrupted
    ? `<div class="interrupted-reply">${badge("Partial reply", "warn")}${inferenceMessage({role: "user", content: chat.interrupted.prompt})}${chat.interrupted.content ? inferenceMessage({role: "assistant", content: chat.interrupted.content}) : '<p class="hint">No reply text was received.</p>'}<p class="hint">This attempt did not finish in the browser. Partial text is not included in your next conversation.</p></div>` : "";
  const pending = chat.pending
    ? `${inferenceMessage({role: "user", content: chat.draft})}<article class="chat-message assistant"><div class="chat-author">Model</div><p id="inference-stream-status" class="chat-wait" role="status">${chat.partial?.content ? "Receiving reply…" : "Waiting for the model…"}</p><div id="inference-stream-text" class="chat-text">${esc(chat.partial?.content || "")}</div></article>` : "";
  const error = chat.error
    ? `<div class="inference-error" role="alert"><strong>Request needs attention</strong><p>${esc(chat.error)}</p>${chat.requestId ? `<span class="mono">${esc(chat.requestId)}</span><div>${button("Check request", "inference-check", "", "text-button")}</div>` : ""}</div>`
    : "";
  const controls = config
    ? `<div class="endpoint-status">${badge(endpoint.enabled ? "Enabled" : "Disabled", endpoint.enabled ? "good" : "")}${badge(config.aws ? "AWS IAM" : endpoint.credential_configured ? "Key configured" : inferenceKeyProvider(endpoint) ? "Use your key" : "Key missing", config.aws || endpoint.credential_configured ? "" : "warn")}</div><p class="hint">${config.aws ? "Identity is checked again on every request." : "Configuration only. Availability is checked when you send."}</p><div class="endpoint-details"><span class="eyebrow">Destination</span><strong>${esc(config.model)}</strong><code>${esc(config.base_url)}</code><small>Revision: ${esc(config.model_revision)}</small></div><div class="request-allowance"><strong>${endpoint.requests_remaining}</strong><span>requests left <small>of ${config.limits.max_requests} total</small></span></div><dl class="inference-limits"><dt>Output ceiling</dt><dd>${config.limits.max_output_tokens.toLocaleString()} tokens</dd><dt>Conversation limit</dt><dd>${config.limits.max_input_chars.toLocaleString()} characters</dd><dt>In flight</dt><dd>${endpoint.pending} / ${config.limits.max_concurrency}</dd></dl><div class="endpoint-details"><span class="eyebrow">Data permission</span><p>${esc(config.data_policy_ref)}</p></div>${inferenceCaptureDetails(config)}<p class="hint">${config.pricing ? `Token estimate uses operator rates reviewed ${esc(config.pricing.reviewed_on)}. Source: ${esc(config.pricing.source)}. Other charges may apply.` : "No token prices configured. Cost stays unknown."}</p><p class="hint">Failed requests count and keep their budget hold. The local allowance does not cap your provider bill.</p>`
    : `<ol class="inference-steps"><li><strong>Choose your endpoint</strong><span>Amazon Bedrock first. Your private AWS endpoint when ready.</span></li><li><strong>Set a shared budget</strong><span>Start small. Review holds and charges as you go.</span></li><li><strong>Register once, use anywhere</strong><span>Studio, CLI and API share the same limits.</span></li></ol>`;
  const rows = state.inferenceRequests
    .filter((r) => !config || (endpoint.alias ? r.model === chat.model : r.endpoint === config.name))
    .slice(0, 10);
  return (
    `<div class="playground-actions"><div class="playground-allowance">${endpoint ? `<span>${esc(endpoint.requests_remaining)} requests left</span>${endpoint.budget ? `<span>${budgetMoney(endpoint.budget.available_usd)} available</span><small>${budgetMoney(endpoint.budget.config.reserve_per_request_usd)} held per request</small>` : ""}` : ""}</div>${button("Use API", "inference-code")}</div>` +
    (endpoint?.alias ? `<p class="method-note"><strong>${esc(chat.model)}</strong> → ${esc(config.name)} · Version ${endpoint.alias.revision} ${button("Manage name", "inference-alias-open", `data-name="${esc(chat.model)}"`, "text-button")}</p>` : "") +
    `<div class="inference-layout chat-focused"><section class="panel chat-panel" aria-label="Conversation"><div class="chat-toolbar">${selector}${supportsStreaming ? `<label class="inference-mode"><input id="inference-streaming" type="checkbox" ${chat.stream ? "checked" : ""} ${chat.pending ? "disabled" : ""} /> Stream reply</label>` : ""}${button("New chat", "inference-new", chat.pending ? "disabled" : "", "text-button")}</div><div class="chat-scroll" aria-live="polite" aria-busy="${chat.pending}">${chat.sample ? sample : chat.messages.length ? chat.messages.map(inferenceMessage).join("") : chat.pending || chat.interrupted ? "" : welcome}${interrupted}${pending}</div>${error}${chat.sample ? "" : composer}<p class="chat-privacy">Conversation is sent to the selected endpoint. ${config?.trace?.consent ? `The operator also captures ${esc(config.trace.consent.fields.join(", "))} for ${config.trace.consent.retention_days} ${config.trace.consent.retention_days === 1 ? "day" : "days"} under its configured permission policy.` : "Faraday keeps request metadata; prompts and replies stay in this tab."} Reload or disconnect to clear the tab. The provider’s retention rules still apply.</p></section></div>` +
    `<details class="playground-settings" ${!endpoint ? "open" : ""}><summary>Connection, budget & limits</summary>${awsReadinessCard(endpoint)}${inferenceBudgetCard(endpoint)}<section class="panel endpoint-panel"><div class="panel-head"><h3>${config ? "Endpoint details" : "Start with a model"}</h3></div><div class="panel-body">${controls}</div></section></details>` +
    panel(
      "Recent requests",
      rows.length
        ? `<div class="table-wrap"><table><thead><tr><th>Request</th><th>Status</th><th>Time</th><th>Tokens</th><th>Est. token cost</th></tr></thead><tbody>${rows.map((r) => `<tr><td><button class="row-button mono" data-action="inference-record" data-id="${r.id}">${short(r.id)}</button><small>${esc(r.endpoint)}</small></td><td>${badge(r.status)}</td><td>${r.elapsed_ms == null ? "Unknown" : `${(r.elapsed_ms / 1000).toFixed(2)} s`}</td><td>${r.usage?.total_tokens ?? "Unknown"}</td><td>${inferenceCost(r.estimated_token_cost_usd)}</td></tr>`).join("")}</tbody></table></div>`
        : '<div class="panel-body"><p class="muted">No requests yet. This history contains metadata. Opt-in content appears in the trace inbox.</p></div>',
      button("Refresh", "inference-refresh", "", "text-button"),
    ) +
    '<details class="playground-help"><summary>Request history & streaming</summary><p>Latest 10 matching records from the last 50 requests. This chat is text-only. Native tool calls are available in workflow comparisons and the API. Streaming needs support from the selected model. Turn it off for non-streaming endpoints. Stopping closes this stream; provider charges may continue.</p></details>'
  );
}
async function refreshInference() {
  const epoch = state.epoch, chat = state.inference, version = ++chat.readVersion;
  const current = () => epoch === state.epoch && chat === state.inference && version === chat.readVersion;
  chat.usagePending = true;
  try {
    const [endpoints, inferenceRequests, inferenceAliases] = await Promise.all([
      api("/v1/inference/endpoints"),
      api("/v1/inference/requests"),
      api("/v1/inference/aliases"),
    ]);
    if (!current()) return;
    Object.assign(state, { endpoints, inferenceRequests, inferenceAliases });
    chat.usageError = "";
    // Telemetry is independent of the answer and request accounting.
    refreshTraceData().catch(() => {});
  } catch (error) {
    if (current()) chat.usageError = "Usage could not be updated. Refresh usage before sending another request.";
    throw error;
  } finally {
    if (current()) chat.usagePending = false;
  }
}
function resetInferenceConversation(model = state.inference.model) {
  if (state.inference.pending) return;
  Object.assign(state.inference, {
    view: "playground",
    model,
    messages: [],
    draft: "",
    error: "",
    requestId: "",
    sample: false,
    partial: null,
    interrupted: null,
    stopRequested: false,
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
  const providerHeaders = {};
  if (inferenceKeyProvider(endpoint)) {
    const input = $("#inference-private-key");
    const key = input?.value || "";
    if (!key && endpoint.credential_configured === false) {
      notify("Enter your provider key for this reply.", true);
      input?.focus();
      return;
    }
    if (key) {
      if (chat.stream || /[^!-~]|,/.test(key)) {
        notify("Turn streaming off and check the key for spaces.", true);
        return;
      }
      providerHeaders["X-Faraday-Provider"] = endpoint.config.provider;
      providerHeaders["X-Faraday-Provider-Key"] = key;
      input.value = "";
    }
  }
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
  chat.readVersion++; // Ignore metadata reads that began before this request.
  chat.error = "";
  chat.requestId = crypto.randomUUID();
  chat.partial = {content: ""};
  chat.interrupted = null;
  chat.stopRequested = false;
  chat.controller = new AbortController();
  render();
  try {
    const result = await api("/v1/chat/completions", {
      method: "POST",
      raw: chat.stream,
      signal: chat.controller.signal,
      headers: { "Idempotency-Key": chat.requestId, ...providerHeaders,
        ...(!chat.stream ? {"X-Faraday-Queue-Seconds": "15"} : {}),
        ...(endpoint.alias ? {"X-Faraday-Alias-Digest": endpoint.alias.digest} : {}) },
      timeoutMs:
        (endpoint.config.limits.timeout_seconds + (chat.stream ? 0 : 15) +
          (endpoint.config.aws ? 65 : 5)) *
        1000,
      body: JSON.stringify({ model: chat.model, messages, stream: chat.stream,
        ...(chat.stream ? {stream_options: {include_usage: true}} : {}) }),
    });
    if (epoch !== state.epoch) return;
    let answer, record;
    if (chat.stream) {
      const streamed = await readInferenceStream(result, chat.requestId, chat.model, text => {
        chat.partial.content = text;
        queueInferencePaint();
      }, () => epoch === state.epoch);
      answer = streamed.message;
      record = streamed.record;
    } else {
      answer = result.choices[0].message;
      record = result.faraday;
    }
    if (epoch !== state.epoch) return;
    chat.messages.push(
      { role: "user", content },
      { ...answer, record },
    );
    chat.draft = "";
  } catch (error) {
    if (epoch !== state.epoch) return;
    chat.error = chat.stopRequested
      ? "Stream stopped. The provider may still finish or charge for this request. Check its outcome before another attempt."
      : error.message;
    if (error.notAdmitted) {
      chat.requestId = "";
    } else if (chat.stopRequested || !error.status || error.status >= 500) {
      chat.interrupted = {requestId: chat.requestId, prompt: content,
        content: chat.partial?.content || "", reviewed: false};
    }
  } finally {
    if (epoch === state.epoch) {
      cancelInferencePaint();
      chat.pending = false;
      chat.controller = null;
      chat.usagePending = true;
      // Show a completed answer immediately. Accounting reads can take much
      // longer, but the next billable request stays blocked until they succeed.
      if (state.page === "inference") {
        render();
        const scroll = $(".chat-scroll");
        if (scroll) scroll.scrollTop = scroll.scrollHeight;
      }
      try {
        await refreshInference();
      } catch {} // Usage recovery has its own status; never relabel a received answer.
      if (epoch === state.epoch && state.page === "inference") {
        render();
        const scroll = $(".chat-scroll");
        if (scroll) scroll.scrollTop = scroll.scrollHeight;
        $("#inference-prompt")?.focus({ preventScroll: true });
      }
    }
  }
}
function inferenceCode() {
  showInferenceQuickstart();
}
async function inferenceAction(action, element) {
  if (action === "inference-view" || action.startsWith("inference-catalog-")) return inferenceCatalogAction(action, element);
  if (action.startsWith("inference-example-")) return inferenceQuickstartAction(action, element);
  if (action.startsWith("inference-alias-")) return inferenceAliasAction(action, element);
  if (action === "inference-stop" && state.inference.pending) {
    state.inference.stopRequested = true;
    state.inference.controller?.abort();
    element.disabled = true;
    element.textContent = "Stopping…";
  }
  if (action === "inference-retry-reviewed" && state.inference.interrupted) {
    state.inference.interrupted.reviewed = true;
    $("#detail-dialog").close();
    render();
    $("#inference-prompt")?.focus();
  }
  if (action.startsWith("inference-saved-")) return inferenceSavedAction(action, element);
  if (action.startsWith("inference-access-")) return inferenceAccessAction(action, element);
  await inferenceBudgetAction(action, element);
  if (action === "inference-aws-check") {
    const endpoint = inferenceEndpoint(),
      epoch = state.epoch;
    if (!endpoint?.config.aws || state.inference.checkingAws) return;
    state.inference.checkingAws = endpoint.config.name;
    render();
    try {
      const result = await api(
        `/v1/inference/endpoints/${endpoint.config.name}/readiness`,
        { method: "POST", timeoutMs: 120000 },
      );
      if (epoch === state.epoch)
        state.inference.readiness[endpoint.config.name] = result;
    } finally {
      if (epoch === state.epoch) {
        state.inference.checkingAws = "";
        render();
      }
    }
  }
  if (action === "inference-aws-plan") {
    const endpoint = inferenceEndpoint();
    const plan = await api(
      `/v1/inference/endpoints/${endpoint.config.name}/access-plan`,
    );
    state.inference.accessPlan = plan;
    showDetail(
      "Review AWS access",
      "No resources changed",
      `<p>This proposal is scoped to the registered account, region and model. Review the workload role and its existing permissions before applying anything in AWS.</p><div class="button-row">${button("Download access plan", "inference-plan-download", "", "primary")}</div>${rawDetails(plan, "Proposed policies and review steps")}`,
    );
  }
  if (action === "inference-plan-download" && state.inference.accessPlan)
    saveBlob(
      new Blob([json(state.inference.accessPlan) + "\n"], {
        type: "application/json",
      }),
      "aws-access-plan.json",
    );
  if (action === "inference-new") resetInferenceConversation();
  if (action === "inference-refresh") {
    await refreshInference();
    render();
  }
  if (action === "inference-code") inferenceCode();
  if (action === "inference-setup") {
    Object.assign(state.inference, {setupDraft: null, setupEditing: null, setupSave: null});
    await inferenceSetup();
  }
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
    let record;
    try { record = await api(`/v1/inference/requests/${id}`); }
    catch (error) {
      if (error.status !== 404 || state.inference.interrupted?.requestId !== id) throw error;
      showDetail("Request not recorded", "CHECKED THIS INSTANCE",
        `<p>No record is available for ${esc(id)}. This check cannot rule out a request still arriving or a provider charge. A new attempt uses a new ID and can incur another charge.</p>${button("Allow a new request", "inference-retry-reviewed")}`);
      return;
    }
    // Stop can race the worker's final ledger write. Refresh the allowance after
    // reading the outcome so a completed stop does not leave a stale busy state.
    await refreshInference();
    const retry = state.inference.interrupted?.requestId === id && record.status !== "pending"
      ? `<p>A new request can incur another charge. The partial reply is kept only in this tab and is not added to the conversation sent to the model.</p>${button("Allow a new request", "inference-retry-reviewed")}` : "";
    showDetail(
      `Request ${short(id)}`,
      "Metadata only",
      `${comparisonReturn(element.dataset.runId)}${badge(record.status)}${inferenceMetrics(record)}<p>Conversation text is not stored. A completed record cannot replay a lost answer. Pending calls need operator review if the runner has stopped.</p>${record.status === "pending" ? button("Check again", "inference-record", `data-id="${esc(id)}"`) : ""}${retry}${inferenceChargeDetails(record, element.dataset.runId)}${rawDetails(record, "Request metadata")}`,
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
  const epoch = state.epoch;
  const [catalog, budgets] = await Promise.all([
    api("/v1/providers"),
    api("/v1/inference/budgets"),
  ]);
  if (epoch !== state.epoch) return;
  $("#detail-dialog").close();
  state.inference.configuration = null;
  state.inference.accessPlan = null;
  const fields = [
    {
      name: "provider",
      label: "Provider",
      required: true,
      value: "bedrock",
      options: catalog.providers
        .map((p) => ({
          value: p.id,
          label: p.name,
        })),
    },
    slugField("name", "Endpoint name", "my-model"),
    {
      name: "budget",
      label: "Inference budget",
      value: "",
      options: [
        { value: "", label: "Attach after registration" },
        ...budgets.map((b) => ({
          value: b.config.name,
          label: `${b.config.name} · ${budgetMoney(b.available_usd)} available`,
        })),
      ],
      hint: "Choose a shared allowance now or attach one from Budgets later. Sending is blocked until a budget is attached.",
    },
    {
      name: "auth_mode",
      label: "AWS authentication",
      value: "iam",
      required: true,
      options: [
        { value: "iam", label: "IAM role or local profile" },
        { value: "key", label: "Existing Bedrock API key" },
      ],
      hint: "Credentials stay on the host. No AWS secret is entered here.",
    },
    {
      name: "aws.bedrock_api",
      label: "Bedrock interface",
      value: "converse",
      advanced: true,
      options: [
        { value: "converse", label: "Converse · Claude and other supported models" },
        { value: "chat-completions", label: "Chat Completions · compatible models only" },
      ],
    },
    {
      name: "aws_routing",
      label: "Model routing",
      value: "regional",
      options: [
        { value: "regional", label: "One AWS region" },
        { value: "profile", label: "Reviewed region group" },
      ],
      hint: "Some frontier models require a region group. Review every destination before sending data.",
    },
    {
      name: "aws.inference_profile.identifier",
      label: "Inference profile ID",
      required: true,
      placeholder: "us.anthropic.claude-sonnet-4-6",
    },
    {
      name: "aws.inference_profile.destination_regions",
      label: "Approved destination regions",
      required: true,
      placeholder: "us-east-1, us-east-2, us-west-2",
      hint: "AWS may process requests in any listed region. Changes block new requests.",
    },
    {
      name: "aws.inference_profile.reviewed_sha256",
      label: "Reviewed routing digest",
      advanced: true,
      pattern: "[a-f0-9]{64}",
      maxLength: 64,
      hint: "The AWS check provides this digest. Review it before enabling requests.",
    },
    {
      name: "aws.account_id",
      label: "AWS account ID",
      required: true,
      pattern: "[0-9]{12}",
      maxLength: 12,
      placeholder: "123456789012",
      hint: "Requests stop if the host signs in to a different account.",
    },
    {
      name: "aws.profile",
      label: "Local AWS profile",
      maxLength: 100,
      pattern: "[A-Za-z0-9_.-]{1,100}",
      advanced: true,
      hint: "Optional. Leave blank on EKS to use the workload role and standard AWS credential chain.",
    },
    {
      name: "network_mode",
      label: "VPC connection",
      value: "regional",
      required: true,
      options: [
        { value: "regional", label: "Add later" },
        { value: "private", label: "Use an existing VPC endpoint" },
      ],
      hint: "Add later uses the regional AWS endpoint without enforcing a private route.",
    },
    {
      name: "aws.private_route.vpc_id",
      label: "VPC ID",
      required: true,
      pattern: "vpc-([a-f0-9]{8}|[a-f0-9]{17})",
      placeholder: "vpc-…",
    },
    {
      name: "aws.private_route.endpoint_id",
      label: "VPC endpoint ID",
      required: true,
      pattern: "vpce-([a-f0-9]{8}|[a-f0-9]{17})",
      placeholder: "vpce-…",
      hint: "The bedrock-runtime interface endpoint. Private DNS must be enabled.",
    },
    {
      name: "aws.private_route.policy_sha256",
      label: "Reviewed endpoint policy SHA-256",
      pattern: "[a-f0-9]{64}",
      maxLength: 64,
      advanced: true,
      hint: "Optional for checking. Required before private inference. See the access plan for review steps.",
    },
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
      name: "tool_calling",
      label: "Tool support",
      value: "disabled",
      required: true,
      options: [
        { value: "disabled", label: "Text only" },
        { value: "native", label: "Native function calls" },
      ],
      hint: "Enable when this model and server support sequential function calls. Needed for workflow RL comparisons.",
    },
    {
      name: "chat_template_ref",
      label: "Template or provider contract",
      required: true,
      maxLength: 500,
      hint: "Record the deployed template and parser version. For a managed model, reference the provider's tool contract and state that its template is private.",
    },
    {
      name: "chat_template_sha256",
      label: "Chat template SHA-256",
      pattern: "[a-f0-9]{64}",
      maxLength: 64,
      advanced: true,
      hint: "Optional for managed providers. For your own model, use the training report's template hash and verify the server uses that file.",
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
      hint: "Variable name only. OpenAI and Anthropic also accept a key per reply in the playground.",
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
      name: "capture_metadata",
      label: "Capture request metadata in the trace inbox",
      type: "checkbox",
      hint: "Save IDs, timing, token counts and outcomes for seven days. Prompts, replies and tool results stay off.",
    },
    slugField("trace.project", "Trace project", "workflow-review"),
    slugField("trace.workflow", "Trace workflow", "shipment-review"),
    {
      name: "trace.evidence_kind",
      label: "Trace data origin",
      value: "",
      required: true,
      options: [
        { value: "", label: "Choose data origin" },
        { value: "synthetic", label: "Synthetic test data" },
        { value: "customer", label: "Approved customer data" },
      ],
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
      name: "reasoning_effort",
      label: "Reasoning effort",
      value: "",
      options: [{value: "", label: "Model default"}, "none", "minimal", "low", "medium", "high", "xhigh", "max"],
      hint: "Use a value supported by the exact model. Reasoning counts toward output tokens and cost.",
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
      name: "pricing.cached_input_usd_per_million",
      label: "Cached input USD per million tokens",
      type: "number",
      min: 0,
      max: 10000,
      step: "any",
      advanced: true,
      hint: "Optional. If set, a response must report cached-token usage for a cost estimate.",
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
      hint: "Input and output rates, review date and source are required. Cached input is optional. Estimates are not invoices.",
    },
  ];
  for (const f of fields)
    if (Object.hasOwn(state.inference.setupDraft || {}, f.name))
      f.value = state.inference.setupDraft[f.name];
  openForm(
    state.inference.setupEditing ? "Edit model setup" : "Add an inference endpoint",
    "Choose a destination and limits. Save your choices, then approve them on the host when ready. No model request is sent.",
    fields,
    "Review endpoint",
    async (v) => {
      const setup = {
        limits: {},
        temperature: v.sampling === "zero" ? 0 : null,
      };
      for (const [key, value] of Object.entries(v)) {
        if (key.startsWith("limits.")) setup.limits[key.slice(7)] = value;
        else if (key.startsWith("aws.private_route."))
          ((setup.aws ||= {}).private_route ||= {})[key.slice(18)] = value;
        else if (key.startsWith("aws.inference_profile."))
          ((setup.aws ||= {}).inference_profile ||= {})[key.slice(22)] = key.endsWith("destination_regions") ? value.split(",").map(x => x.trim()).filter(Boolean) : value;
        else if (key.startsWith("aws."))
          (setup.aws ||= {})[key.slice(4)] = value;
        else if (key.startsWith("pricing."))
          (setup.pricing ||= {})[key.slice(8)] = value;
        else if (key.startsWith("trace."))
          (setup.trace ||= {})[key.slice(6)] = value;
        else if (
          ![
            "sampling",
            "auth_mode",
            "network_mode",
            "aws_routing",
            "capture_metadata",
          ].includes(key)
        )
          setup[key] = value;
      }
      if (v.capture_metadata) {
        setup.trace.source_kind = "inference";
        setup.trace.source_ref = `inference:${v.name}`;
      }
      if (v.provider === "bedrock" && v.auth_mode === "iam")
        (setup.aws ||= {}).region = v.region;
      const config = await post("/v1/inference/configuration", setup);
      if (epoch !== state.epoch) return;
      reviewInferenceSetup(config);
    },
  );
  $("#action-form").dataset.inferenceSetup = "true";
  $("#action-form").inferenceProviderCatalog = catalog.providers;
  updateInferenceFields();
}
function updateInferenceFields() {
  const form = $("#action-form");
  if (form.dataset.inferenceSetup !== "true") return;
  const provider = form.elements.provider.value;
  const preset = form.inferenceProviderCatalog?.find(p => p.id === provider);
  const frontier = preset?.workflow_protocol === "json_actions";
  if (form.dataset.lastProvider && form.dataset.lastProvider !== provider) {
    form.elements.sampling.value = frontier ? "default" : "zero";
    form.elements.completion_limit_parameter.value = "";
    form.elements.reasoning_effort.value = "";
  }
  form.dataset.lastProvider = provider;
  if (frontier) form.elements.tool_calling.value = "disabled";
  form.elements.tool_calling.disabled = frontier;
  const reasoning = form.elements.reasoning_effort;
  reasoning.disabled = !["openai", "gemini", "river", "custom"].includes(provider);
  reasoning.closest("label").hidden = reasoning.disabled;
  const iam = provider === "bedrock" && form.elements.auth_mode.value === "iam";
  const converse = iam && form.elements.namedItem("aws.bedrock_api").value === "converse";
  const profile = converse && form.elements.aws_routing.value === "profile";
  if (converse) form.elements.tool_calling.value = "disabled";
  form.elements.tool_calling.disabled = frontier || converse;
  form.elements.tool_calling.closest("label").hidden = frontier || converse;
  const privateRoute = iam && form.elements.network_mode.value === "private";
  for (const name of [
    "trace.project",
    "trace.workflow",
    "trace.evidence_kind",
  ]) {
    const field = form.elements.namedItem(name);
    field.disabled = !form.elements.capture_metadata.checked;
    field.closest("label").hidden = field.disabled;
  }
  for (const name of ["chat_template_ref", "chat_template_sha256"]) {
    const field = form.elements.namedItem(name);
    field.disabled = form.elements.tool_calling.value !== "native";
    field.closest("label").hidden = field.disabled;
  }
  for (const name of [
    "base_url",
    "api_key_env",
    "region",
    "auth_mode",
    "aws.account_id",
    "aws.profile",
    "aws.bedrock_api",
    "aws_routing",
    "aws.inference_profile.identifier",
    "aws.inference_profile.destination_regions",
    "aws.inference_profile.reviewed_sha256",
    "network_mode",
    "aws.private_route.vpc_id",
    "aws.private_route.endpoint_id",
    "aws.private_route.policy_sha256",
  ]) {
    const field = form.elements.namedItem(name);
    field.disabled = name.startsWith("aws.inference_profile.")
      ? !profile
      : name === "aws_routing"
        ? !converse
        : name.startsWith("aws.private_route.")
      ? !privateRoute
      : ["aws.account_id", "aws.profile", "aws.bedrock_api", "network_mode"].includes(name)
        ? !iam
        : name === "api_key_env"
          ? iam
          : ["region", "auth_mode"].includes(name)
            ? provider !== "bedrock"
            : provider !== "custom";
    field.closest("label").hidden = field.disabled;
  }
  const key = form.elements.api_key_env;
  const defaults = ["PRIVATE_MODEL_API_KEY", ...(form.inferenceProviderCatalog || []).map(p => p.api_key_env)];
  if (defaults.includes(key.value)) key.value = preset?.api_key_env || "PRIVATE_MODEL_API_KEY";
  let note = form.querySelector("[data-provider-note]");
  if (!note) {
    note = document.createElement("p"); note.className = "hint"; note.dataset.providerNote = "true";
    form.elements.provider.closest("label").append(note);
  }
  note.textContent = iam ? "Uses the host's AWS identity and regional Bedrock access. Review the account and data region before approval." : preset?.note || "";
}
document.addEventListener("input", (event) => {
  if (event.target.id === "inference-prompt")
    state.inference.draft = event.target.value;
  if (event.target.closest("#action-form")?.dataset.inferenceSetup === "true")
    state.inference.setupDraft = Object.fromEntries(
      [...$("#action-form").querySelectorAll("input[name],select[name]")].map(
        (input) => [
          input.name,
          input.type === "checkbox" ? input.checked : input.value,
        ],
      ),
    );
});
document.addEventListener("change", (event) => {
  if (event.target.id === "inference-streaming" && !state.inference.pending)
    state.inference.stream = event.target.checked;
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
