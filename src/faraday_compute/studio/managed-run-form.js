"use strict";

function managedModelOptions(catalog) {
  return catalog.models.filter(m => m.kind === "causal-lm" && m.methods.some(method => managedMethods[method]));
}
function managedAllowedMethods(catalog, model) {
  return (managedModelOptions(catalog).find(m => m.name === model)?.methods || [])
    .filter(method => managedMethods[method]);
}
function managedObjectives(catalog) {
  const models = managedModelOptions(catalog);
  return Object.keys(managedMethods).filter(method => models.some(m => m.methods.includes(method)));
}
function compatibleModels(catalog, method) {
  return managedModelOptions(catalog).filter(m => m.methods.includes(method)).map(m => m.name);
}
function managedLearningRate(method) {
  return ({dpo: 0.00005, reward: 0.00005, grpo: 0.000005})[method] || 0.0002;
}
function managedRewards(catalog, dataset, model) {
  const rewards = catalog.reward_models ?? catalog.models.filter(m => m.kind === "reward-model");
  return rewards.filter(r => (!r.dataset || r.dataset === dataset) && (!r.models || r.models.includes(model)))
    .map(r => ({value: r.name, label: r.run_id ? `${r.label} · ${r.feedback_origin} · ${r.run_id.slice(0, 8)}` : r.name}));
}
function managedRunRequest(values, id, draft = null) {
  if (draft) values = {...values, "recipe.method": draft.spec.method};
  const recipe = {}, evaluation = {};
  for (const [key, value] of Object.entries(values)) {
    if (key.startsWith("recipe.")) recipe[key.slice(7)] = value;
    if (key.startsWith("evaluation.")) evaluation[key.slice(11)] = value;
  }
  const result = {id, name: values.name, source: {kind: "datasets", id: values.source},
    model: values.model, recipe, evaluation,
    max_training_usd: String(values.max_training_usd), max_serving_usd: String(values.max_serving_usd),
    training_timeout_seconds: values.training_timeout_seconds, serving_seconds: values.serving_seconds,
    serving_requests: values.serving_requests};
  if (recipe.method === "grpo") result.reward_model = values.reward_model;
  if (recipe.method === "reward") {
    result.max_serving_usd = "0";
    result.serving_seconds = result.serving_requests = 1;
    result.evaluation = {};
    result.feedback_origin = values.feedback_origin;
    result.feedback_ref = values.feedback_ref;
  }
  if (draft) {
    delete result.name;
    delete result.source;
    delete result.model;
    delete result.recipe.method;
    delete result.recipe.max_steps;
    result.expected_digest = draft.digest;
  }
  return result;
}
async function openManagedRun(draft = null) {
  if (!requireConnection()) return;
  if (state.managed.pending) { navigate("training"); return; }
  const epoch = state.epoch, opening = ++managedOpening;
  const [catalog, readiness] = await Promise.all([
    api("/v1/managed-runs/catalog"),
    draft ? api(`/v1/managed-runs/drafts/${encodeURIComponent(draft.id)}`) : null,
  ]);
  if (epoch !== state.epoch || opening !== managedOpening || !connected()) return;
  if (draft && readiness.digest !== draft.digest) throw Error("This draft changed. Reopen it before starting a run.");
  if (draft && !readiness.ready) throw Error(readiness.blockers.join(". "));
  state.managed.catalog = catalog;
  if (!catalog.available) { render(); throw Error(catalog.reason || "Managed compute is unavailable. Save a learning draft while your operator connects it."); }
  const models = managedModelOptions(catalog);
  if (!models.length) throw Error("No base models have a supported managed training method. Ask your operator to register one.");
  const datasets = art("datasets").filter(a => !a.project || a.project === catalog.project);
  if (!draft && !datasets.length) { navigate("data"); notify("Prepare a dataset before starting training."); return; }
  const id = crypto.randomUUID(), rate = catalog.compute_rate;
  const rates = rate.gpu_rates;
  const rateLabel = rates
    ? `Training from ${managedMoney(Math.min(...Object.values(rates.training)))}/h · Serving from ${managedMoney(Math.min(...Object.values(rates.serving)))}/h · ${managedMoney(rate.hourly_usd)}/h max`
    : `${managedMoney(rate.hourly_usd)} / compute hour`;
  const objectives = managedObjectives(catalog), method = draft?.spec.method || objectives[0];
  const compatible = compatibleModels(catalog, method);
  const maxTraining = catalog.time_limits?.training_seconds || 86400, maxServing = catalog.time_limits?.serving_seconds || 86400;
  const trainingTime = Math.min(900, maxTraining), servingTime = Math.min(900, maxServing);
  const number = (name, label, value, min, max, step = 1) => ({name, label, value, type: "number", min, max, step, required: true, advanced: true});
  const fields = [
    {name: "name", label: "Run name", required: true, maxLength: 20, pattern: "[a-z][a-z0-9]*(?:-[a-z0-9]+)*", placeholder: "support-v1", hint: "Up to 20 characters. Start with a letter; use lowercase letters, numbers and single hyphens."},
    {name: "source", label: "Dataset", required: true, options: [{value: "", label: "Choose prepared data"}, ...datasets.map(d => ({value: d.id, label: d.name}))]},
    {name: "recipe.method", label: "Training method", required: true, value: method, options: objectives.map(value => ({value, label: managedMethods[value]}))},
    {name: "model", label: "Base model", required: true, value: compatible[0], options: compatible.map(value => ({value, label: value}))},
    {...number("recipe.lora_rank", "LoRA rank", 16, 1, 128), advanced: false, hint: "A smaller rank trains fewer parameters."},
    {...number("recipe.max_steps", "Training steps", 64, 1, 10000), advanced: false},
    {name: "reward_model", label: "Reward model", required: true, options: [{value: "", label: "Choose a reward model"}]},
    {name: "feedback_origin", label: "Preference source", required: true, value: catalog.synthetic_only ? "synthetic" : "", options: [...(catalog.synthetic_only ? [] : [{value: "", label: "Choose preference source"}, {value: "human", label: "Human-reviewed preferences"}]), {value: "synthetic", label: "Synthetic preferences"}]},
    {name: "feedback_ref", label: "Review evidence", required: true, maxLength: 1000, hint: "A reference establishing where the preferences came from."},
    {name: "max_training_usd", label: "Training compute allowance (USD)", required: true, pattern: "[0-9]+(?:\\.[0-9]{1,6})?", value: managedCost(rate.hourly_usd, trainingTime + (rate.cleanup_seconds || 0), rate.run_overhead_usd)},
    {name: "max_serving_usd", label: "Evaluation + serving compute allowance (USD)", required: true, pattern: "[0-9]+(?:\\.[0-9]{1,6})?", value: managedCost(rate.hourly_usd, servingTime + (rate.cleanup_seconds || 0))},
    number("recipe.max_length", "Sequence length", 2048, 16, 32768),
    number("recipe.learning_rate", "Learning rate", managedLearningRate(method), 0.000001, 0.01, "any"),
    number("recipe.batch_size", "Batch size", 1, 1, 32),
    number("recipe.gradient_accumulation_steps", "Gradient accumulation", 2, 1, 128),
    number("recipe.num_generations", "RL generations per prompt", 2, 2, 16),
    number("recipe.max_completion_length", "RL completion tokens", 256, 1, 8192),
    number("recipe.kl_beta", "RL reference penalty", 0.04, 0.000001, 1, "any"),
    {name: "evaluation.metric", label: "Evaluation metric", required: true, value: "exact_match", advanced: true, options: [{value: "exact_match", label: "Exact match"}, {value: "contains", label: "Contains expected answer"}, {value: "json_match", label: "JSON match"}]},
    number("evaluation.min_score", "Required evaluation score (0–1)", 0.9, 0, 1, 0.01),
    number("evaluation.max_samples", "Maximum held-out examples", 100, 1, 1000),
    number("evaluation.max_tokens", "Evaluation output tokens", 256, 1, 8192),
    number("evaluation.request_timeout_seconds", "Evaluation request timeout (seconds)", 30, 1, 120),
    number("training_timeout_seconds", "Training time limit (seconds)", trainingTime, 1, maxTraining),
    number("serving_seconds", "Evaluation + serving time limit (seconds)", servingTime, 1, maxServing),
    number("serving_requests", "Inference request allowance", Math.min(5, catalog.inference_allowance?.remaining_requests || 5), 1, 10000),
  ];
  const bound = new Set(["name", "source", "model", "recipe.method", "recipe.max_steps"]);
  const summary = draft ? `<section class="managed-draft-summary"><strong>${esc(draft.spec.name)}</strong><span>Revision ${esc(draft.revision)}</span>${kv([
    ["Data", esc(draft.source.name)], ["Base model", esc(draft.spec.model_choice)],
    ["Method", esc(managedMethods[draft.spec.method])], ["Training steps", esc(draft.spec.max_steps)],
  ])}</section>` : "";
  openForm(draft ? "Review training run" : "New training run", draft ? "Set the budget, then start training." : "Choose a method and train a LoRA adapter.",
    draft ? fields.filter(f => !bound.has(f.name)) : fields, "Start run", async values => {
    if (epoch !== state.epoch || !connected()) throw Error("The connection changed. Reopen the run form.");
    const path = draft ? `/v1/managed-runs/drafts/${encodeURIComponent(draft.id)}` : "/v1/managed-runs";
    const run = await submitManagedRun(managedRunRequest(values, id, draft), false, path);
    if (epoch !== state.epoch || !connected()) return;
    $("#action-dialog").close();
    render();
    if (run) {
      try { await inspectManagedRun(run.id); }
      catch { notify("Run saved. Open it from Training runs to check progress.", true); }
    } else notify("Submission interrupted. Check its status before starting another run.", true);
  }, {extra: summary + `<div class="managed-form-summary"><span>${catalog.execution === "local-qualification" ? "Local CPU · Synthetic data only" : rateLabel}</span><p id="managed-cost-summary"></p><small>${rates ? "Lowest rate first, subject to capacity. " : ""}Storage and shared infrastructure are separate.</small>${catalog.execution === "local-qualification" ? "" : managedAllowance(catalog)}</div>`});
  $("#action-form").dataset.managedRun = "true";
  $("#action-form").dataset.managedDraftMethod = draft?.spec.method || "";
  $("#action-form").dataset.rewardDataset = draft?.spec.source?.id || "";
  $("#action-form").dataset.rewardBase = draft?.spec.model_choice || "";
  if (!draft) {
    const form = $("#action-form"), source = form.elements.namedItem("source");
    source.addEventListener("change", () => {
      const metric = datasets.find(d => d.id === source.value)?.metric;
      if (["json_match", "exact_match", "contains"].includes(metric))
        form.elements.namedItem("evaluation.metric").value = metric;
    });
    addManagedPreview(fields, id, epoch);
  }
  updateManagedRunFields();
}
function addManagedPreview(fields, id, epoch) {
  const form = $("#action-form"), root = $("#action-fields");
  const panel = document.createElement("section");
  panel.className = "managed-api-preview";
  panel.innerHTML = '<div class="button-row"><button type="button" class="text-button" id="check-run">Check run &amp; view API request</button>' +
    '<button type="button" class="text-button" hidden id="copy-run">Copy JSON</button></div>' +
    '<small role="status">Checking a run uses no GPU time.</small><div hidden><code>POST /v1/managed-runs</code><pre></pre></div>';
  root.append(panel);
  const preview = panel.querySelector("pre"), status = panel.querySelector("small");
  const copy = $("#copy-run"), check = $("#check-run");
  let revision = 0;
  const body = () => managedRunRequest(parseFields(form, fields), id);
  const clear = () => {
    revision++;
    preview.textContent = "";
    preview.parentElement.hidden = copy.hidden = true;
    status.textContent = "Checking a run uses no GPU time.";
    check.disabled = false;
  };
  // This panel is replaced on each dialog opening. Do not keep credentials or a stale draft.
  const events = new AbortController();
  form.addEventListener("input", clear, {signal: events.signal});
  form.addEventListener("change", clear, {signal: events.signal});
  $("#action-dialog").addEventListener("close", () => events.abort(), {once: true});
  check.addEventListener("click", async () => {
    clear();
    if (!form.reportValidity()) return;
    const ticket = revision;
    const active = () => ticket === revision && state.epoch === epoch && connected() &&
      panel.isConnected && $("#action-dialog").open;
    check.disabled = true;
    status.textContent = "Checking data and allowances…";
    try {
      const request = body();
      const result = await api("/v1/managed-runs/prepare", {method: "POST", body: JSON.stringify(request)});
      if (!active()) return;
      if (result.reserved !== false || result.request.id !== id) throw Error("Check the run again.");
      // Preserve the exact Studio body, including its idempotency ID.
      preview.textContent = JSON.stringify(request, null, 2);
      status.textContent = `${result.training_file} · ${managedMoney(result.compute_hold_usd)} compute · up to ${managedMoney(result.inference_hold_usd)} in requests. Nothing reserved.`;
      preview.parentElement.hidden = copy.hidden = false;
    } catch (e) {
      if (active()) status.textContent = e.message;
    } finally { if (active()) check.disabled = false; }
  });
  copy.addEventListener("click", async () => {
    if (!preview.textContent || epoch !== state.epoch || !connected() ||
        preview.textContent !== JSON.stringify(body(), null, 2)) { clear(); return; }
    try { await navigator.clipboard.writeText(preview.textContent); notify("Run JSON copied"); }
    catch { notify("Select the JSON to copy it manually.", true); }
  });
}
function updateManagedRunFields() {
  const form = $("#action-form");
  if (form.dataset.managedRun !== "true") return;
  const item = name => form.elements.namedItem(name), catalog = state.managed.catalog;
  let method = form.dataset.managedDraftMethod;
  if (!method) {
    method = item("recipe.method").value;
    const select = item("model"), previous = select.value, allowed = compatibleModels(catalog, method);
    if (select.dataset.method !== method) {
      const lr = item("recipe.learning_rate");
      if (select.dataset.method && Number(lr.value) === managedLearningRate(select.dataset.method))
        lr.value = String(managedLearningRate(method));
      select.innerHTML = allowed.map(value => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
      select.value = allowed.includes(previous) ? previous : allowed[0] || "";
      select.dataset.method = method;
    }
  }
  const show = (names, visible) => names.forEach(name => {
    const input = item(name);
    input.disabled = !visible;
    input.closest("label").hidden = !visible;
  });
  show(["reward_model", "recipe.num_generations", "recipe.max_completion_length", "recipe.kl_beta"], method === "grpo");
  show(["feedback_origin", "feedback_ref"], method === "reward");
  show(["max_serving_usd", "serving_seconds", "serving_requests", "evaluation.metric",
    "evaluation.min_score", "evaluation.max_samples", "evaluation.max_tokens",
    "evaluation.request_timeout_seconds"], method !== "reward");
  if (method === "grpo") {
    const select = item("reward_model"), previous = select.value;
    const options = managedRewards(catalog, form.dataset.rewardDataset || item("source")?.value,
      form.dataset.rewardBase || item("model")?.value);
    const prompt = options.length ? "Choose a reward model" : "Train a reward model on this dataset first";
    select.innerHTML = `<option value="">${prompt}</option>` + options.map(o =>
      `<option value="${esc(o.value)}">${esc(o.label)}</option>`).join("");
    select.value = options.some(o => o.value === previous) ? previous : options.length === 1 ? options[0].value : "";
  }
  const rate = catalog.compute_rate;
  const training = Number(item("training_timeout_seconds").value), serving = Number(item("serving_seconds").value);
  if (method === "reward") {
    $("#managed-cost-summary").textContent = Number.isInteger(training) && training > 0 && training <= 86400
      ? `${managedMoney(managedCost(rate.hourly_usd, training + (rate.cleanup_seconds || 0), rate.run_overhead_usd))} training. Saves a scorer for GRPO. No inference endpoint.`
      : "Choose a training time limit.";
    return;
  }
  const valid = [training, serving].every(n => Number.isInteger(n) && n >= 1 && n <= 86400);
  $("#managed-cost-summary").textContent = valid
    ? `Required allowance: ${managedMoney(managedCost(rate.hourly_usd, training + (rate.cleanup_seconds || 0), rate.run_overhead_usd))} training + ${managedMoney(managedCost(rate.hourly_usd, serving + (rate.cleanup_seconds || 0)))} evaluation and serving.${rate.cleanup_seconds ? " Includes a cleanup reserve." : ""}`
    : "Choose time limits from 1 to 86,400 seconds.";
}

async function openSavedServing(parent) {
  if (!/^[a-f0-9]{32}$/.test(parent) || !connected()) throw Error("Reopen the saved model.");
  if (state.managed.pending) throw Error("Check the previous submission in Training first.");
  const epoch = state.epoch, path = "/v1/managed-runs/" + parent + "/serve";
  const max = state.managed.catalog?.time_limits?.serving_seconds || 86400;
  const id = crypto.randomUUID();
  let quote, revision = 0, timer;
  openForm("Start inference", "Use one GPU across batches. It stops at the first limit.", [
    {name: "serving_seconds", type: "number", label: "Time limit, including startup (seconds)", value: Math.min(max, 900), min: 1, max, step: 1, required: true},
    {name: "serving_requests", type: "number", label: "Requests after evaluation", value: 5, min: 1, max: 9999, step: 1, required: true},
    {name: "idle_seconds", type: "number", label: "Stop after idle seconds", value: max > 120 ? 120 : 0, min: 0, max, step: 1, required: true,
      hint: "Starts when ready. Each reply resets the timer. Set 0 to disable."},
  ], "Start serving", async values => {
    if (current() && quote?.serving?.session_id && ["reuse", "wait"].includes(quote.action)) {
      const existing = quote.serving.session_id;
      $("#action-dialog").close();
      await inspectManagedRun(existing);
      return;
    }
    if (!current() || !quote || quote.serving_seconds !== Number(values.serving_seconds) ||
        (quote.idle_seconds || 0) !== Number(values.idle_seconds ?? 0) ||
        quote.serving_requests !== Number(values.serving_requests)) throw Error("Wait for a current cost estimate.");
    const {serving_seconds, serving_requests, max_serving_usd, quote_sha256} = quote;
    const run = await submitManagedRun({id, serving_seconds, serving_requests, idle_seconds: quote.idle_seconds || 0, max_serving_usd, quote_sha256}, false, path);
    if (epoch !== state.epoch || !connected()) return;
    $("#action-dialog").close();
    if (state.modelInventory) state.modelInventory.loaded = false;
    render();
    if (!run) { notify("Check the submission in Training before trying again.", true); return; }
    try { await inspectManagedRun(run.id); }
    catch { notify("Session saved. Check its status in Training.", true); }
  }, {extra: `<div class="session-quote">
    <div class="session-quote-facts" id="serving-facts"></div>
    <p id="serving-cost" role="status"></p>
    <small>The hold covers the time limit and cleanup. Storage and shared infrastructure are separate.</small>
  </div>`});
  const box = $("#serving-cost"), submit = $("#action-submit");
  const current = () => epoch === state.epoch && connected() && $("#action-dialog").open && box.isConnected;
  const form = $("#action-form").elements;
  const time = form.namedItem("serving_seconds"), count = form.namedItem("serving_requests"), idle = form.namedItem("idle_seconds");
  async function refresh(delay) {
    clearTimeout(timer);
    const ticket = ++revision;
    quote = null;
    submit.disabled = true;
    submit.textContent = "Start serving";
    $("#serving-facts").replaceChildren?.();
    if (!time.checkValidity() || !count.checkValidity() || !idle.checkValidity()) {
      box.textContent = "Enter the limits to see the cost.";
      return;
    }
    box.textContent = "Checking limits and budget…";
    const seconds = Number(time.value), requests = Number(count.value), idleSeconds = Number(idle.value);
    if (idleSeconds && (idleSeconds < 10 || idleSeconds >= seconds)) {
      box.textContent = "Use 0 or at least 10 idle seconds, below the time limit.";
      return;
    }
    const update = async () => {
      if (!current() || ticket !== revision) return;
      try {
        const q = await api(path + "?serving_seconds=" + seconds + "&serving_requests=" + requests +
          "&idle_seconds=" + idleSeconds + "&prefer_warm=true");
        if (!current() || ticket !== revision) return;
        if (q?.run_id === parent && ["reuse","wait"].includes(q.action) && /^[a-f0-9]{32}$/.test(q.serving?.session_id)) {
          quote = q;
          box.textContent = (q.action === "reuse" ? "GPU already running." : "GPU already starting.") + " Existing limits apply. No new compute hold.";
          submit.textContent = "View session";
          submit.disabled = false;
          return;
        }
        if (q?.run_id !== parent || q.action !== "start" || (q.idle_seconds || 0) !== idleSeconds ||
            q.serving_seconds !== seconds || q.serving_requests !== requests ||
            !/^[a-f0-9]{64}$/.test(q.quote_sha256) || !Number.isFinite(Number(q.max_serving_usd)) ||
            !Number.isFinite(Number(q.inference_reserve_per_request_usd))) throw Error("Unable to verify this estimate. Reopen the model.");
        const observed = Number(q.original_startup_ms);
        const facts = [["Training", "Weights saved"], ["Parallel requests", Number.isInteger(q.max_concurrency) ? "Up to " + q.max_concurrency : "Unknown"]];
        if (observed > 0) facts.push(["First startup", sessionDuration(observed / 1000)]);
        $("#serving-facts").innerHTML = facts.map(([label, value]) =>
          `<div><span>${esc(label)}</span><strong>${esc(value)}</strong></div>`).join("");
        const short = observed >= seconds * 1000;
        box.textContent = (short ? "This limit may expire before the model is ready. " : "") +
          managedMoney(q.max_serving_usd) + " compute hold · " +
          managedMoney(requests * Number(q.inference_reserve_per_request_usd)) + " request hold · No training charge";
        box.className = short ? "session-caution" : "";
        quote = q;
        submit.disabled = false;
      } catch (error) {
        if (current() && ticket === revision) box.textContent = error.message;
      }
    };
    if (delay) timer = setTimeout(update, 250);
    else await update();
  }
  for (const field of [time, count, idle]) field.addEventListener("input", () => refresh(true));
  await refresh(false);
}
