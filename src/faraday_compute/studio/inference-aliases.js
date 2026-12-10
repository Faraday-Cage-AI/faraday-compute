"use strict";

function inferenceModelOptions() {
  const model = state.inference.model, names = state.inferenceAliases?.items || [];
  return `${names.length ? `<optgroup label="Model names">${names.map(a => `<option value="${esc(a.name)}" ${a.name === model ? "selected" : ""}>${esc(a.name)}${a.blocker ? " · Unavailable" : ""}</option>`).join("")}</optgroup>` : ""}<optgroup label="Endpoints">${state.endpoints.map(e => `<option value="${esc(e.config.name)}" ${e.config.name === model ? "selected" : ""}>${esc(e.config.name)}${e.enabled ? "" : " · Disabled"}</option>`).join("")}</optgroup>`;
}

async function showInferenceAliases(after = "") {
  const epoch = state.epoch;
  const page = await api(`/v1/inference/aliases?after=${encodeURIComponent(after)}`);
  if (epoch !== state.epoch) return;
  const items = after ? [...state.inferenceAliases.items, ...page.items] : page.items;
  state.inferenceAliases = {...page, items};
  showDetail("Model names", "INFERENCE",
    `<p>Keep one name in your application. Switch its target when a new version is ready.</p>
    <div class="button-row">${button("Create model name", "inference-alias-new", "", "primary")}${button("Find by name", "inference-alias-find")}</div>
    ${page.errors.length ? '<p class="alert-box">Some names could not be verified. Refresh before using them.</p>' : ""}
    ${items.length ? `<div class="budget-list">${items.map(item => `<article class="budget-list-item"><div><strong>${esc(item.name)}</strong><p>${esc(item.endpoint)} · Version ${item.revision}</p>${badge(!item.enabled ? "Paused" : item.blocker ? "Unavailable" : "Active", !item.enabled || item.blocker ? "warn" : "good")}</div>${button("Open", "inference-alias-open", `data-name="${esc(item.name)}"`)}</article>`).join("")}</div>` : '<p class="muted">No model names yet. Start with a registered endpoint.</p>'}
    ${page.next_cursor ? button("Load more", "inference-alias-list", `data-after="${esc(page.next_cursor)}"`) : ""}`);
}

function showInferenceAlias(record) {
  state.inference.aliasRecord = record;
  const target = record.target;
  showDetail(record.name, `MODEL NAME · VERSION ${record.revision}`,
    `${badge(!record.enabled ? "Paused" : record.blocker ? "Unavailable" : "Active", record.enabled && !record.blocker ? "good" : "warn")}
    <p><code>${esc(record.name)}</code> → <strong>${esc(record.endpoint)}</strong></p>
    ${record.blocker ? `<p class="alert-box">${esc(record.blocker)}</p>` : ""}
    <div class="button-row">${button("Use model", "inference-alias-use", record.blocker ? "disabled" : "", "primary")}${button("Switch target", "inference-alias-promote")}${button("History & rollback", "inference-alias-history")}${button(record.enabled ? "Pause name" : "Resume name", "inference-alias-state", "", "text-button")}</div>
    <p class="hint">Applications still need access to the target. Switching does not reset budgets or change requests already in flight.</p>
    ${target ? `<details><summary>Target, budget & data permission</summary>${inferenceSetupSummary(target.config, target.budget)}</details>` : ""}
    <details><summary>Version details</summary>${kv([["Changed", esc(timestamp(record.at))], ["By", esc(record.actor)], ["Reason", esc(record.reason)], ["Project", esc(record.project)]])}<pre class="code">${esc(record.digest)}</pre></details>
    <div class="button-row">${button("Refresh", "inference-alias-open", `data-name="${esc(record.name)}"`)}${button("All model names", "inference-alias-list", "", "text-button")}</div>`);
}

async function editInferenceAlias(current = null, preferred = "") {
  const epoch = state.epoch;
  await refreshInference();
  if (epoch !== state.epoch) return;
  const endpoints = state.endpoints.filter(e => e.enabled && e.budget && (!current || e.budget.config.project === current.project));
  if (!endpoints.length) {
    showDetail("Connect an endpoint first", "MODEL NAMES",
      `<p>A model name points to an endpoint registered on this host with a shared budget.</p>${button("Add endpoint", "inference-setup", "", "primary")}`);
    return;
  }
  $("#detail-dialog").close();
  openForm(current ? `Switch ${current.name}` : "Create model name", "Choose the endpoint your application should use.", [
    ...(current ? [] : [slugField("name", "Model name", "")]),
    {name: "endpoint", label: "Target endpoint", required: true, value: preferred || current?.endpoint || endpoints[0].config.name,
      options: endpoints.map(e => ({value: e.config.name, label: `${e.config.name} · ${e.config.model_revision}`}))},
    {name: "reason", label: "Reason", type: "textarea", rows: 2, required: true, maxLength: 1000, placeholder: "Evaluation passed, release reference, or reason for the change"},
  ], "Review target", values => {
    const target = endpoints.find(e => e.config.name === values.endpoint);
    const body = {endpoint: target.config.name, endpoint_digest: target.digest, budget_digest: target.budget.digest, reason: values.reason,
      ...(current ? {expected_digest: current.digest} : {name: values.name})};
    reviewInferenceAlias({name: current?.name || values.name, action: current ? "promote" : "create", body, target, current});
  });
}

function reviewInferenceAlias(draft, saving = false) {
  state.inference.aliasDraft = draft;
  const target = draft.target;
  showDetail(`${draft.action === "create" ? "Create" : draft.action === "rollback" ? "Restore" : "Switch"} ${draft.name}`, "REVIEW ROUTING",
    `<p>${draft.current ? `${esc(draft.current.endpoint)} → ` : "Target: "}<strong>${esc(target.config.name)}</strong></p>
    ${kv([["Model", esc(target.config.model)], ["Revision", esc(target.config.model_revision)], ["Destination", esc(target.config.base_url)], ["Data permission", esc(target.config.data_policy_ref)], ["Budget", `${esc(target.budget.config.name)} · ${budgetMoney(target.budget.available_usd)} available`], ["Reason", esc(draft.body.reason)]])}
    ${inferenceCaptureDetails(target.config)}
    <p class="hint">Future requests use this target. Existing requests keep their target and charges. Applications need an explicit grant for this endpoint.</p>
    ${draft.current && !draft.current.enabled ? '<p class="method-note">This name will stay paused.</p>' : ""}
    <div class="button-row">${button(saving ? "Saving…" : "Apply change", "inference-alias-save", saving ? "disabled" : "", "primary")}${button("Cancel", "inference-alias-list", saving ? "disabled" : "", "text-button")}</div>`);
}

async function saveInferenceAlias() {
  const chat = state.inference, draft = chat.aliasDraft, epoch = state.epoch;
  if (!draft || chat.aliasSaving) return;
  chat.aliasSaving = true;
  reviewInferenceAlias(draft, true);
  try {
    const path = draft.action === "create" ? "/v1/inference/aliases" : `/v1/inference/aliases/${encodeURIComponent(draft.name)}/${draft.action}`;
    const record = await post(path, draft.body);
    if (epoch !== state.epoch) return;
    chat.aliasDraft = null;
    showInferenceAlias(record);
    refreshInference().catch(() => {});
  } catch (error) {
    if (epoch !== state.epoch) return;
    chat.aliasDraft = null;
    showDetail("Check the model name", "CHANGE NOT CONFIRMED",
      `<p>${esc(error.message)}</p><p>Open the current version before trying another change.</p>${button("Check current version", "inference-alias-open", `data-name="${esc(draft.name)}"`, "primary")}${button("All model names", "inference-alias-list", "", "text-button")}`);
  } finally {
    if (epoch === state.epoch) chat.aliasSaving = false;
  }
}

async function inferenceAliasHistory(after = 0) {
  const name = state.inference.aliasRecord?.name, epoch = state.epoch;
  if (!name) return;
  const [current, history] = await Promise.all([
    api(`/v1/inference/aliases/${encodeURIComponent(name)}`),
    api(`/v1/inference/aliases/${encodeURIComponent(name)}/events?after=${after}`),
  ]);
  if (epoch !== state.epoch) return;
  state.inference.aliasRecord = current;
  state.inference.aliasHistory = history.items;
  showDetail(`${name} history`, "MODEL VERSIONS",
    `<p>Restoring a target creates a new version. Its access, lease and budget must still be valid.</p><div class="budget-list">${history.items.map(item => `<article class="budget-list-item"><div><strong>Version ${item.revision} · ${esc(item.endpoint)}</strong><p>${esc(item.action.replaceAll("_", " "))} · ${esc(timestamp(item.at))}</p><p>${esc(item.reason)}</p></div>${item.revision < current.revision ? button("Restore target", "inference-alias-restore", `data-revision="${item.revision}"`) : badge("Current")}</article>`).join("")}</div>${history.next_cursor ? button("More history", "inference-alias-history", `data-after="${history.next_cursor}"`) : ""}${button("Back to model", "inference-alias-open", `data-name="${esc(name)}"`, "text-button")}`);
}

async function inferenceAliasAction(action, element) {
  const chat = state.inference, epoch = state.epoch;
  if (chat.aliasSaving) return;
  if (action === "inference-alias-list") return showInferenceAliases(element.dataset.after || "");
  if (action === "inference-alias-new") return editInferenceAlias(null, element.dataset.endpoint || "");
  if (action === "inference-alias-save") return saveInferenceAlias();
  if (action === "inference-alias-find") {
    $("#detail-dialog").close();
    return openForm("Find model name", "Open a name, including one outside the current page.", [slugField("name", "Model name")], "Open", async values => {
      const record = await api(`/v1/inference/aliases/${encodeURIComponent(values.name)}`);
      if (epoch === state.epoch) showInferenceAlias(record);
    });
  }
  if (action === "inference-alias-open") {
    const record = await api(`/v1/inference/aliases/${encodeURIComponent(element.dataset.name)}`);
    if (epoch === state.epoch) showInferenceAlias(record);
    return;
  }
  const current = chat.aliasRecord;
  if (!current) return;
  if (action === "inference-alias-promote") return editInferenceAlias(current);
  if (action === "inference-alias-history") return inferenceAliasHistory(Number(element.dataset.after || 0));
  if (action === "inference-alias-restore") {
    const old = chat.aliasHistory?.find(item => item.revision === Number(element.dataset.revision));
    if (!old) return;
    const target = await api(`/v1/inference/endpoints/${encodeURIComponent(old.endpoint)}`);
    if (epoch !== state.epoch) return;
    if (target.digest !== old.endpoint_digest || target.budget?.digest !== old.budget_digest)
      throw new Error("The old target or budget changed. Open the current version.");
    $("#detail-dialog").close();
    return openForm(`Restore ${current.name}`, `Use the target from version ${old.revision}.`, [{name: "reason", label: "Reason", type: "textarea", rows: 2, required: true, maxLength: 1000}], "Review target", values => {
      reviewInferenceAlias({name: current.name, action: "rollback", current, target, body: {expected_digest: current.digest, to_revision: old.revision, reason: values.reason}});
    });
  }
  if (action === "inference-alias-state") {
    $("#detail-dialog").close();
    return openForm(`${current.enabled ? "Pause" : "Resume"} ${current.name}`, "Existing requests may still finish. Other model names are unchanged.", [{name: "reason", label: "Reason", type: "textarea", rows: 2, required: true, maxLength: 1000}], current.enabled ? "Pause name" : "Resume name", async values => {
      try {
        const result = await post(`/v1/inference/aliases/${encodeURIComponent(current.name)}/state`, {expected_digest: current.digest, enabled: !current.enabled, reason: values.reason});
        if (epoch !== state.epoch) return;
        showInferenceAlias(result);
        refreshInference().catch(() => {});
      } catch (error) { throw new Error(`${error.message} Reopen the model name before retrying.`); }
    });
  }
  if (action === "inference-alias-use" && !chat.pending) {
    await refreshInference();
    if (epoch !== state.epoch) return;
    // A lookup may have found a name beyond the first listing page.
    const record = await api(`/v1/inference/aliases/${encodeURIComponent(current.name)}`);
    if (epoch !== state.epoch) return;
    state.inferenceAliases.items = [...state.inferenceAliases.items.filter(a => a.name !== record.name), record];
    if (record.blocker) return showInferenceAlias(record);
    $("#detail-dialog").close(); state.page = "inference";
    resetInferenceConversation(record.name);
  }
}
