"use strict";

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
      ? `<div class="table-wrap"><table><thead><tr><th>Learning draft</th><th>Method & model</th><th>Next step</th><th></th></tr></thead><tbody>${records.map((d) => `<tr><td><button class="row-button" data-action="training-draft-open" data-id="${d.id}">${esc(d.spec.name)}</button><small>Revision ${d.revision} · saved ${esc(date(d.updated_at))}</small></td><td>${esc(trainingOptions[d.spec.method].short)}<small>${esc(d.spec.model_choice || "Model can be chosen later")}</small></td><td>${esc(d.missing[0] || (d.plan_id ? "Review job plan" : "Connect compute when ready"))}</td><td>${button("Resume", "training-draft-open", `data-id="${d.id}"`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`
      : empty(
          state.filter ? "No matching drafts" : "Start with a learning draft",
          "Choose what to teach and save your choices. Data, models and compute can be added as you go.",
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
      : "Save your choices now. You can choose a model, connect compute and review a budget later.",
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
        label: "Base model and revision",
        value: spec.model_choice || "",
        maxLength: 300,
        placeholder: "Choose later, or enter a model and revision",
        hint: "A planning note. Confirm the mounted model weights before running a job.",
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
        model_choice: value.model_choice?.trim() || null,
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
        navigate("training");
        await inspectLearningDraft(saved.id);
        notify("Learning draft saved. Come back when you are ready.");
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
  $("#action-form").dataset.learningDraft = "true";
  updateLearningDraftFields();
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
}

async function inspectLearningDraft(id) {
  const epoch = state.epoch;
  const d = await api(`/v1/training-drafts/${id}`);
  if (epoch !== state.epoch) return;
  $("#action-dialog").close();
  state.selected = { type: "training-draft", id, record: d };
  const data = d.source;
  showDetail(
    d.spec.name,
    "Learning draft",
    `<div class="button-row">${data?.kind === "environments" ? button("Back to workflow", "env-open", `data-id="${esc(data.id)}"`, "text-button") : ""}${badge("Saved", "good")}${badge(`Revision ${d.revision}`)}${data ? badge(data.evidence_kind) : ""}</div><p class="muted">Saved in this workspace. Saving a learning draft does not start training.</p>` +
      `<div class="learning-progress"><div><small>01 · Reviewed data</small><strong>${esc(data?.name || "Choose later")}</strong><span>${data ? `${data.counts.train} train · ${data.counts.dev} dev · ${data.counts.test} test` : "Add examples when ready"}</span></div><div><small>02 · Model & method</small><strong>${esc(trainingOptions[d.spec.method].short)}</strong><span>${esc(d.spec.model_choice || "Model can be chosen later")}</span></div><div><small>03 · Compute</small><strong>${d.plan_id ? "Job plan saved" : "Connect later"}</strong><span>${d.plan_id ? "Open the job for its approval and execution status" : "Add a compute setup and budget when ready"}</span></div></div>` +
      `${d.missing.length ? `<div class="alert-box"><strong>Before connecting compute</strong><ul>${d.missing.map((m) => `<li>${esc(m)}</li>`).join("")}</ul></div>` : '<p class="hint">Local data hashes checked. Your model choice is a planning note; verify model identity and staged files before running.</p>'}` +
      `<div class="detail-actions">${button("Edit choices", "training-draft-edit", `data-id="${id}"`)}${d.plan_id ? button("Review job plan", "plan", `data-id="${d.plan_id}"`, "primary") : button("Connect compute", "training-draft-compute", `data-id="${id}" ${d.ready_for_setup ? "" : "disabled"}`, "primary")}${data?.kind === "environments" ? button("Compare models first", "env-compare", `data-id="${data.id}"`) : ""}</div>` +
      `<p class="hint">You can stop after comparing existing models if training adds no value. Budgets and cluster approval are required before any training submission.</p>` +
      `${
        data
          ? `<details><summary>Data version and approvals</summary>${kv([
              ["Version", `<span class="mono">${esc(data.id)}</span>`],
              ["Training file", esc(data.file)],
              ["File SHA-256", `<span class="mono">${esc(data.sha256)}</span>`],
              ["Project", esc(data.policies[0].project)],
            ])}<p>Source approvals and review history stay attached to this draft and its job plan.</p><p class="hint">Existing environment and dataset copies have separate retention. Withdrawing a source trace does not automatically remove this draft or an existing job.</p>${rawDetails(data, "Recorded data approvals")}</details>`
          : ""
      }` +
      `<div class="button-row">${button("Revision history", "training-draft-events", `data-id="${id}"`, "text-button")}${button("Download choices", "training-draft-download", "", "text-button")}</div><div id="learning-draft-history"></div><details><summary>CLI commands</summary><pre class="code">${esc(`faraday train show ${id}\nfaraday train update ${id} choices.json --expected-digest ${d.digest}\nfaraday train plan ${id} compute.json --expected-digest ${d.digest}`)}</pre></details>`,
  );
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
    const epoch = state.epoch;
    const d = await api(`/v1/training-drafts/${b.dataset.id}`);
    if (epoch !== state.epoch) return;
    if (!d.ready_for_setup) return inspectLearningDraft(d.id);
    if (!state.workspace.cluster_configured) {
      showDetail(
        "Connect compute when ready",
        "Learning draft saved",
        `<p>Your choices for <strong>${esc(d.spec.name)}</strong> are saved. The operator has no target cluster configured yet.</p><p>Use Deployment to check the cluster connection and save a reusable compute setup. Then return to this draft to choose its image, staged model, storage and compute budget.</p><div class="button-row">${button("Open deployment", "page", 'data-id="deployment"', "primary")}${button("Back to draft", "training-draft-open", `data-id="${d.id}"`)}</div>`,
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
        `<h3>Saved revisions and job plans</h3>${events.map((e) => `<div class="file-row"><span>${esc(labelStatus(e.action))} · ${esc(timestamp(e.at))}<small>${esc(e.actor)}</small></span><span>${e.detail.revision ? `Revision ${e.detail.revision}` : `Job ${short(e.detail.plan_id)}`}</span></div>`).join("")}`;
  }
}
