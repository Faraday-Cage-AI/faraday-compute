"use strict";

const manualDraftModel = "__manual__";
let learningDraftModels = null;

function learningDraftModelChoices(catalog, method, selected = "") {
  const models = (catalog?.models || []).filter(m => m.kind === "causal-lm" && m.methods.includes(method));
  return [
    {value: "", label: "Choose later"},
    ...models.map(m => ({value: m.name, label: m.name})),
    ...(selected && selected !== manualDraftModel && !models.some(m => m.name === selected)
      ? [{value: selected, label: `${selected} · Saved choice`}] : []),
    {value: manualDraftModel, label: "Enter a model manually…"},
  ];
}

function currentLearningDraftModels(view) {
  return view === learningDraftModels && view.epoch === state.epoch && connected() &&
    $("#action-dialog").open && $("#action-form").dataset.learningDraft === "true" &&
    $("#action-form").elements.model_choice === view.select;
}

function updateLearningDraftModels() {
  const view = learningDraftModels;
  if (!view || !currentLearningDraftModels(view)) return;
  const form = $("#action-form"), method = form.elements.method.value;
  const selected = view.select.value;
  const choices = learningDraftModelChoices(view.catalog, method, selected);
  view.select.innerHTML = choices.map(o => `<option value="${esc(o.value)}" ${o.value === selected ? "selected" : ""}>${esc(o.label)}</option>`).join("");
  const manual = form.elements.custom_model_choice;
  manual.disabled = selected !== manualDraftModel;
  manual.required = !manual.disabled;
  manual.closest("label").hidden = manual.disabled;
  const model = view.catalog?.models.find(m => m.name === selected);
  const compatible = model?.kind === "causal-lm" && model.methods.includes(method);
  let message = "";
  if (view.loading) message = "Loading models…";
  else if (view.failed) message = "Models couldn’t be loaded. You can still save your draft.";
  else if (selected === manualDraftModel) message = "Enter a model and revision. Registration is checked before training.";
  else if (selected && !compatible) message = "Saved choice isn’t registered for this method. Choose another model before a managed run.";
  else if (choices.length === 2) message = "Models can be added later. Save without choosing one, or enter a model manually.";
  else if (!view.catalog?.available) message = "Compute is offline. You can still choose a model and save.";
  view.hint.textContent = message;
  view.hint.hidden = !message;
}

async function loadLearningDraftModels(view) {
  try {
    const catalog = await api("/v1/managed-runs/catalog");
    if (!currentLearningDraftModels(view)) return;
    view.catalog = catalog;
    state.managed.catalog = catalog;
  } catch {
    if (!currentLearningDraftModels(view)) return;
    view.failed = true;
  }
  view.loading = false;
  updateLearningDraftModels();
}

function learningDraftModelValue(values) {
  const value = values.model_choice === manualDraftModel ? values.custom_model_choice : values.model_choice;
  if (values.model_choice === manualDraftModel && !value?.trim())
    throw Error("Enter a model and revision, or select Choose later.");
  return value?.trim() || null;
}

function learningDraftPlanProvenance(plan) {
  const p = plan.provenance;
  if (!p?.learning_draft_id) return "";
  return `<div class="button-row">${p.source.kind === "environments" ? button("Back to workflow", "env-open", `data-id="${esc(p.source.id)}"`, "text-button") : ""}</div><div class="method-note"><strong>From learning draft, revision ${p.revision}</strong><p>${esc(p.model_choice)} · ${esc(p.source.name)} · ${esc(p.source.file)}</p><p class="hint">${esc(p.verification)}</p>${button("Open learning draft", "training-draft-open", `data-id="${p.learning_draft_id}"`, "text-button")}</div>${rawDetails(p, "Learning draft provenance")}`;
}

function trainingDraftTable() {
  const records = filtered(
    state.trainingDrafts.items,
    (d) =>
      `${d.spec.name} ${d.spec.method} ${d.spec.model_choice || ""} ${d.id}`,
  );
  const errors = state.trainingDrafts.errors.length
    ? '<p class="alert-box">Some learning drafts failed integrity checks. Ask the operator to inspect the store.</p>'
    : "";
  const limited = state.trainingDrafts.truncated
    ? '<p class="hint">Showing the latest 200 drafts. Open older drafts by ID with the CLI.</p>'
    : "";
  return (
    errors +
    limited +
    (records.length
      ? `<div class="table-wrap"><table class="learning-draft-table"><thead><tr><th>Learning draft</th><th>Method & model</th><th>Next step</th><th></th></tr></thead><tbody>${records.map((d) => `<tr><td><button class="row-button" data-action="training-draft-open" data-id="${d.id}">${esc(d.spec.name)}</button><small>Revision ${d.revision} · saved ${esc(date(d.updated_at))}</small></td><td data-label="Method & model">${esc(trainingOptions[d.spec.method].short)}<small>${esc(d.spec.model_choice || "Model can be chosen later")}</small></td><td data-label="Next step">${esc(d.missing[0] || (state.managed.catalog?.available ? "Review training setup" : "Set up compute"))}</td><td>${button("Resume", "training-draft-open", `data-id="${d.id}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`
      : empty(
          state.filter ? "No matching drafts" : "No learning drafts yet",
          "",
          button("New learning draft", "training-draft-new"),
          "training",
        ))
  );
}

function trainingTables() {
  return (
    panel(
      "Learning drafts",
      trainingDraftTable(),
      "",
      state.trainingDrafts.items.length,
    ) +
    panel(
      "Compute job plans",
      planTable(
        filtered(
          plansOf("training"),
          (p) => `${p.spec.name} ${p.id} ${p.status}`,
        ),
      ),
      "",
      plansOf("training").length,
    )
  );
}

function learningDraftForm(method = "sft", datasetId = "", previous = null) {
  if (!requireConnection()) return;
  const epoch = state.epoch;
  const id = previous?.id || crypto.randomUUID();
  const prepared = [...art("datasets"), ...state.environments.items];
  const opened = state.selected?.record;
  if (state.selected?.kind === "environments" && opened?.id === datasetId && !prepared.some(a => a.id === datasetId))
    prepared.push({...opened, name: opened.spec.name, kind: "environments"});
  const selected = prepared.find((a) => a.id === datasetId);
  const spec = previous?.spec || {
    name: selected ? selected.name.slice(0, 20).replace(/-+$/, "") : "",
    method,
    source: selected ? { kind: selected.kind, id: selected.id } : null,
    model_choice: null,
    max_steps: 100,
  };
  openForm(
    previous ? "Edit learning draft" : "New learning draft",
    previous?.plan_id
      ? "Save a new revision. The existing job plan and its approval stay unchanged."
      : "Choose a method and data. Add a model and compute when ready.",
    [
      {
        ...slugField("name", "Draft name", spec.name),
        maxLength: 20,
        pattern: "[a-z][a-z0-9]*(?:-[a-z0-9]+)*",
      },
      {
        name: "method",
        label: "How the model learns",
        value: spec.method,
        required: true,
        options: Object.entries(trainingOptions).map(([value, item]) => ({
          value,
          label: item.title,
        })),
      },
      {
        name: "source",
        label: "Reviewed data",
        value: spec.source ? `${spec.source.kind}:${spec.source.id}` : "",
        options: [
          { value: "", label: "Choose later" },
          ...prepared.map((a) => ({
            value: `${a.kind}:${a.id}`,
            label: `${a.name} · ${a.counts.train} training examples · ${a.evidence_kind}`,
          })),
        ],
        hint: "Only the training partition is used. Development and test examples stay separate.",
      },
      {
        name: "model_choice",
        label: "Base model",
        value: spec.model_choice || "",
        options: learningDraftModelChoices(state.managed.catalog, spec.method, spec.model_choice),
        hint: "Loading models…",
      },
      {
        name: "custom_model_choice",
        label: "Model and revision",
        value: spec.model_choice || "",
        required: true,
        maxLength: 300,
        placeholder: "Model name and exact revision",
      },
      {
        name: "max_steps",
        label: "Maximum training steps",
        type: "number",
        value: spec.max_steps,
        min: 1,
        max: 10000,
        step: 1,
        required: true,
        advanced: true,
      },
    ],
    "Save learning draft",
    async (value) => {
      if (epoch !== state.epoch)
        throw new Error("Reconnect before saving this draft.");
      const source = value.source?.split(":");
      const body = {
        name: value.name,
        method: value.method,
        max_steps: value.max_steps,
        source: source ? { kind: source[0], id: source[1] } : null,
        model_choice: learningDraftModelValue(value),
      };
      try {
        const saved = previous
          ? await api(`/v1/training-drafts/${id}`, {
              method: "PATCH",
              body: json({ expected_digest: previous.digest, spec: body }),
            })
          : await post("/v1/training-drafts", { id, spec: body });
        if (epoch !== state.epoch) return;
        await refresh();
        if (epoch !== state.epoch) return;
        state.managed.tab = "drafts";
        // Wait for the old detail's close event before opening the saved revision.
        // Otherwise it can invalidate the new detail request after navigation.
        const dialog = $("#detail-dialog");
        const closed = dialog.open ? new Promise(resolve => dialog.addEventListener("close", resolve, {once: true})) : Promise.resolve();
        navigate("training");
        await closed;
        if (epoch !== state.epoch) return;
        await inspectLearningDraft(saved.id);
        notify("Learning draft saved.");
      } catch (error) {
        if (epoch === state.epoch && $("#learning-draft-result"))
          $("#learning-draft-result").innerHTML =
            `<p class="hint">If a response was interrupted, reopen the saved draft before retrying. Your choices remain in this form.</p><button type="button" class="text-button" data-action="training-draft-open" data-id="${id}">Check saved draft</button>`;
        throw error;
      }
    },
    {
      extra:
        '<div id="learning-draft-guidance" class="method-note"></div><div id="learning-draft-result" aria-live="polite"></div>',
    },
  );
  const form = $("#action-form");
  form.dataset.learningDraft = "true";
  const select = form.elements.model_choice;
  const hint = select.closest("label").querySelector(".hint");
  hint.setAttribute("role", "status");
  learningDraftModels = {select, hint, epoch, catalog: state.managed.catalog, loading: true, failed: false};
  updateLearningDraftFields();
  void loadLearningDraftModels(learningDraftModels);
}

function updateLearningDraftFields() {
  const form = $("#action-form");
  const method = form.elements.method.value;
  const prepared = [...art("datasets"), ...state.environments.items];
  const source = form.elements.source;
  for (const option of source.options) {
    const item = prepared.find((a) => `${a.kind}:${a.id}` === option.value);
    option.disabled =
      !!option.value &&
      (!item?.files?.[trainingOptions[method].file] ||
        (["sft_env", "grpo_env"].includes(method) &&
          item.kind !== "environments"));
    option.hidden = option.disabled;
  }
  if (source.selectedOptions[0]?.disabled) source.value = "";
  $("#learning-draft-guidance").textContent = trainingOptions[method].text;
  updateLearningDraftModels();
}

function draftManagedHTML(d, readiness) {
  const runs = readiness.items || [];
  const current = readiness.digest === d.digest;
  const blockers = current ? readiness.blockers : ["This draft changed. Reopen it to review the latest choices."];
  return `<section class="detail-section"><h3>Training runs</h3>` +
    (runs.length ? `<div class="table-wrap"><table><thead><tr><th>Run</th><th>Status</th><th>Draft revision</th></tr></thead><tbody>${runs.map(r => `<tr><td>${button(esc(short(r.id)), "managed-open", `data-id="${esc(r.id)}"`, "row-button")}<small>${esc(date(r.created_at))}</small></td><td>${managedBadge(r)}</td><td>${esc(r.learning_draft.revision)}${r.learning_draft.digest !== d.digest ? " · Earlier choices" : ""}</td></tr>`).join("")}</tbody></table></div>` : '<p class="hint">No runs from this draft yet.</p>') +
    (readiness.truncated ? '<p class="hint">Latest 100 runs shown.</p>' : "") +
    (blockers.length ? `<div class="managed-draft-blockers">${blockers.map(message => `<p>${esc(message)}</p>`).join("")}</div>` : "") +
    `<div class="detail-actions">${button("Review training run", "training-draft-compute", `data-id="${esc(d.id)}" ${current && readiness.ready && !state.managed.pending ? "" : "disabled"}`, "primary")}${button("Edit choices", "training-draft-edit", `data-id="${esc(d.id)}"`)}${!state.managed.catalog?.available ? button("Set up compute", "page", 'data-id="deployment"', "text-button") : ""}</div></section>`;
}

async function inspectLearningDraft(id) {
  const epoch = state.epoch, opening = ++managedOpening;
  const [d, readiness] = await Promise.all([
    api(`/v1/training-drafts/${encodeURIComponent(id)}`),
    api(`/v1/managed-runs/drafts/${encodeURIComponent(id)}`).catch(() => null),
  ]);
  if (epoch !== state.epoch || opening !== managedOpening || !connected()) return;
  $("#action-dialog").close();
  state.selected = { type: "training-draft", id: d.id, record: d };
  const data = d.source;
  showDetail(d.spec.name, "Learning draft",
    `<div class="button-row">${data?.kind === "environments" ? button("Back to workflow", "env-open", `data-id="${esc(data.id)}"`, "text-button") : ""}${badge("Saved draft", "good")}${badge(`Revision ${d.revision}`)}${data ? badge(data.evidence_kind) : ""}</div>` +
    `<div class="learning-progress"><div><small>Data</small><strong>${esc(data?.name || "Not selected")}</strong>${data ? `<span>${data.counts.train} train · ${data.counts.dev} dev · ${data.counts.test} test</span>` : ""}</div><div><small>Model & method</small><strong>${esc(trainingOptions[d.spec.method].short)}</strong><span>${esc(d.spec.model_choice || "No model selected")}</span></div><div><small>Training steps</small><strong>${esc(d.spec.max_steps)}</strong></div></div>` +
    (readiness ? draftManagedHTML(d, readiness) : `<section class="method-note"><p>Could not load training availability.</p>${button("Retry", "training-draft-open", `data-id="${esc(d.id)}"`)}${button("Edit choices", "training-draft-edit", `data-id="${esc(d.id)}"`)}</section>`) +
    (data?.kind === "environments" ? button("Compare models first", "env-compare", `data-id="${data.id}"`, "text-button") : "") +
    `<details class="detail-section"><summary>Advanced job plan</summary><div class="button-row">${d.plan_id ? button("Review job plan", "plan", `data-id="${d.plan_id}"`) : button("Configure job plan", "training-draft-plan", `data-id="${d.id}" ${d.ready_for_setup ? "" : "disabled"}`)}</div></details>` +
    (data ? `<details class="detail-section"><summary>Data version and approvals</summary>${kv([
      ["Version", `<span class="mono">${esc(data.id)}</span>`], ["Training file", esc(data.file)],
      ["File SHA-256", `<span class="mono">${esc(data.sha256)}</span>`], ["Project", esc(data.policies[0].project)],
    ])}<p class="hint">Each run keeps its reviewed data version. Source permissions are checked again before training and inference.</p>${rawDetails(data, "Recorded data approvals")}</details>` : "") +
    `<div class="button-row">${button("Revision history", "training-draft-events", `data-id="${d.id}"`, "text-button")}${button("Download choices", "training-draft-download", "", "text-button")}</div><div id="learning-draft-history"></div><details><summary>CLI commands</summary><pre class="code">${esc(`faraday train show ${d.id}\nfaraday train update ${d.id} choices.json --expected-digest ${d.digest}\nfaraday train plan ${d.id} compute.json --expected-digest ${d.digest}`)}</pre></details>`);
}

async function trainingDraftAction(action, b) {
  if (!requireConnection()) return;
  if (action === "training-draft-new") return learningDraftForm();
  if (action === "training-draft-open")
    return inspectLearningDraft(b.dataset.id);
  if (action === "training-draft-edit") {
    const epoch = state.epoch;
    const d = await api(`/v1/training-drafts/${b.dataset.id}`);
    if (epoch === state.epoch)
      learningDraftForm(d.spec.method, d.spec.source?.id, d);
  }
  if (action === "training-draft-compute") {
    const epoch = state.epoch, opening = ++managedOpening;
    const d = await api(`/v1/training-drafts/${encodeURIComponent(b.dataset.id)}`);
    if (epoch !== state.epoch || opening !== managedOpening || !connected()) return;
    return openManagedRun(d);
  }
  if (action === "training-draft-plan") {
    const epoch = state.epoch;
    const d = await api(`/v1/training-drafts/${b.dataset.id}`);
    if (epoch !== state.epoch) return;
    if (!d.ready_for_setup) return inspectLearningDraft(d.id);
    if (!state.workspace.cluster_configured) {
      showDetail(
        "Set up training compute",
        "Learning draft saved",
        `<p>No training cluster is configured. Add a compute setup in Deployment to continue.</p><div class="button-row">${button("Open deployment", "page", 'data-id="deployment"', "primary")}${button("Back to draft", "training-draft-open", `data-id="${d.id}"`)}</div>`,
      );
      return;
    }
    newPlan("training", d.spec.method, d.spec.source.id, d);
  }
  if (action === "training-draft-download")
    saveBlob(
      new Blob([json(state.selected.record.spec)], {
        type: "application/json",
      }),
      `${state.selected.record.spec.name}.json`,
    );
  if (action === "training-draft-events") {
    const epoch = state.epoch;
    const events = await api(`/v1/training-drafts/${b.dataset.id}/events`);
    if (
      epoch === state.epoch &&
      state.selected?.id === b.dataset.id &&
      $("#learning-draft-history")
    )
      $("#learning-draft-history").innerHTML =
        `<h3>Draft history</h3>${events.map((e) => `<div class="file-row"><span>${esc(labelStatus(e.action))} · ${esc(timestamp(e.at))}<small>${esc(e.actor)}</small></span><span>${e.detail.run_id ? button("Open run", "managed-open", `data-id="${esc(e.detail.run_id)}"`, "text-button") : e.detail.revision ? `Revision ${esc(e.detail.revision)}` : `Job ${esc(short(e.detail.plan_id))}`}</span></div>`).join("")}`;
  }
}
