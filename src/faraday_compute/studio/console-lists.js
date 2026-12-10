"use strict";

// Per Datta, Compute build chat, 10 December 2026: use River's compact list
// layout throughout the console, with Faraday branding and less page copy.
function newConsoleLists() {
  return {
    data: { project: "" },
    environments: { tab: "environments", origin: "", status: "" },
    evals: { tab: "workflows" },
  };
}

function consoleHeader(label, tabs, selected, actions) {
  return `<div class="console-list-header"><div class="console-tabs" role="group" aria-label="${esc(label)}">${tabs.map(([value, title, count]) => button(`${esc(title)} <span class="tab-count">${count}</span>`, "console-tab", `data-value="${value}" aria-pressed="${value === selected}"`, "")).join("")}</div><div class="button-row">${actions}</div></div>`;
}

function consoleSelect(key, label, options, selected = "") {
  return `<label class="sr-only" for="console-${key}">${esc(label)}</label><select id="console-${key}" data-console-filter="${key}">${options.map(([value, title]) => `<option value="${esc(value)}" ${value === selected ? "selected" : ""}>${esc(title)}</option>`).join("")}</select>`;
}

function consoleSummary(count, total, noun, active) {
  return `<span>${count} ${noun}${count === 1 ? "" : "s"}${active ? ` of ${total}` : ""}</span>${active ? button("Clear filters", "console-clear", "", "text-button") : ""}`;
}

function consoleEmpty(noun, total, copy, action = "", symbol = "data") {
  return empty(total ? `No matching ${noun}` : `No ${noun} yet`, total ? "Try a different filter." : copy, total ? "" : action, symbol);
}

function matchingData() {
  return filtered(art(state.dataTab), a => `${a.name} ${a.project} ${a.id}`)
    .filter(a => !state.consoleLists.data.project || a.project === state.consoleLists.data.project);
}

function consoleDataTable() {
  const items = matchingData();
  return items.length || !art(state.dataTab).length ? artifactTable(items)
    : consoleEmpty("records", art(state.dataTab).length);
}

function consoleDataPage() {
  const datasets = state.dataTab === "datasets", project = state.consoleLists.data.project;
  const projects = [...new Set([...art("snapshots"), ...art("datasets")].map(a => a.project).concat(project).filter(Boolean))].sort();
  const actions = `<details class="console-menu"><summary>More</summary><div>${button("Load sample", "demo")}${button("Connector commands", "page", 'data-id="developer"')}</div></details>` +
    button(`${icon("plus")} ${datasets ? "Build dataset" : "Import source"}`, datasets ? "build" : "import", "", "primary");
  return consoleHeader("Data views", [["snapshots", "Sources", art("snapshots").length], ["datasets", "Datasets", art("datasets").length]], state.dataTab, actions) +
    `<div class="run-toolbar">${filterControl(datasets ? "Search datasets" : "Search sources")}${consoleSelect("project", "Filter by project", [["", "All projects"], ...projects.map(p => [p, p])], project)}</div><div class="panel" id="filtered-table">${consoleDataTable()}</div><div class="run-summary" id="console-list-summary" role="status">${consoleSummary(matchingData().length, art(state.dataTab).length, datasets ? "dataset" : "source", state.filter || project)}</div>`;
}

function comparisonState(report) { return report.execution?.state || report.status; }

function matchingEnvironments() {
  const filter = state.consoleLists.environments;
  return filtered(state.environments.items, e => `${e.name} ${e.project || ""} ${e.id} ${e.tool_names.join(" ")}`)
    .filter(e => !filter.origin || e.evidence_kind === filter.origin);
}

function matchingWorkflowReports() {
  const filter = state.consoleLists.environments;
  return filtered(state.environmentReports, r => `${r.id} ${r.plan.environment_id} ${environmentName(r.plan.environment_id)} ${r.plan.spec.models.join(" ")} ${comparisonState(r)}`)
    .filter(r => state.page !== "environments" || !filter.status ||
      (filter.status === "active") === ["queued", "running", "stopping"].includes(comparisonState(r)));
}

function environmentName(id) {
  return state.environments.items.find(e => e.id === id)?.name || short(id);
}

function environmentTable(items) {
  if (!items.length) return consoleEmpty("environments", state.environments.items.length,
    "Start with reviewed traces or a sample workflow.", button("Try an example", "env-example"), "training");
  return `<div class="table-wrap"><table class="console-record-table environment-table"><thead><tr><th>Environment</th><th>Tools</th><th>Train / dev / test</th><th>Data</th><th></th></tr></thead><tbody>${items.map(e => `<tr><td><button class="row-button" data-action="env-open" data-id="${esc(e.id)}">${esc(e.name)}</button><small class="mono">${esc(short(e.id))}</small></td><td data-label="Tools">${esc(e.tool_names.slice(0, 2).join(" · ") || "Answer only")}${e.tool_names.length > 2 ? `<small>+${e.tool_names.length - 2} more</small>` : ""}</td><td data-label="Train / dev / test" class="numeric">${e.counts.train} / ${e.counts.dev} / ${e.counts.test}</td><td data-label="Data">${badge(e.evidence_kind)}${e.source_eligibility?.usable === false ? `<small>${badge("Source blocked", "warn")}</small>` : ""}</td><td class="record-actions">${button("Compare", "env-compare", `data-id="${esc(e.id)}" ${sourceUseDisabled(e.source_eligibility)}`, "text-button")}</td></tr>`).join("")}</tbody></table></div>`;
}

function consoleWorkflowTable() {
  const reports = matchingWorkflowReports();
  return reports.length ? environmentReportList(reports) : consoleEmpty("comparisons", state.environmentReports.length,
    "Compare models on a saved environment.", "", "evals");
}

function consoleEnvironmentSummary() {
  const view = state.consoleLists.environments;
  return view.tab === "comparisons"
    ? consoleSummary(matchingWorkflowReports().length, state.environmentReports.length, "comparison", state.filter || view.status)
    : consoleSummary(matchingEnvironments().length, state.environments.items.length, "environment", state.filter || view.origin);
}

function consoleEvaluationTable() {
  const tab = state.consoleLists.evals.tab;
  if (tab === "workflows") return consoleWorkflowTable();
  if (tab === "plans") return planTable(filtered(plansOf("evaluation"), p => `${p.spec.name} ${p.id} ${p.status} ${p.spec.model || ""}`));
  const reports = filtered(state.reports, r => `${r.id} ${Object.keys(r.targets).join(" ")} ${r.evidence_kind}`);
  return reports.length || !state.reports.length ? reportTable(reports) : consoleEmpty("comparisons", state.reports.length);
}

function consoleEvaluationPage() {
  const tab = state.consoleLists.evals.tab;
  const action = tab === "plans" ? button(`${icon("plus")} New evaluation`, "new-plan", 'data-kind="evaluation"', "primary")
    : tab === "models" ? button("Compare models", "compare-help", "", "primary")
    : button(`${icon("plus")} New comparison`, "console-compare", "", "primary");
  return consoleHeader("Evaluation views", [["workflows", "Workflow runs", state.environmentReports.length], ["models", "Model comparisons", state.reports.length], ["plans", "Job plans", plansOf("evaluation").length]], tab, action) +
    `<div class="run-toolbar">${filterControl(tab === "plans" ? "Search plans" : "Search comparisons")}</div><div class="panel" id="filtered-table">${consoleEvaluationTable()}</div>` +
    `<details class="console-tools"><summary>Quality, cost and load tests</summary>${decisionPanel()}${loadPanel()}<div class="button-row">${button("Release check", "release-check")}</div></details>`;
}

function paintConsoleList() {
  const page = state.page;
  if (!["data", "environments", "evals"].includes(page) || !$("#filtered-table")) return;
  $("#filtered-table").innerHTML = page === "data" ? consoleDataTable() : page === "evals" ? consoleEvaluationTable()
    : state.consoleLists.environments.tab === "comparisons" ? consoleWorkflowTable() : environmentTable(matchingEnvironments());
  if ($("#console-list-summary")) $("#console-list-summary").innerHTML = page === "data"
    ? consoleSummary(matchingData().length, art(state.dataTab).length, state.dataTab === "datasets" ? "dataset" : "source", state.filter || state.consoleLists.data.project)
    : consoleEnvironmentSummary();
}

function consoleListAction(action, b) {
  if (action === "console-tab") {
    const allowed = {data: ["snapshots", "datasets"], environments: ["environments", "comparisons"], evals: ["workflows", "models", "plans"]}[state.page];
    if (!allowed?.includes(b.dataset.value)) return;
    if (state.page === "data") state.dataTab = b.dataset.value;
    else state.consoleLists[state.page].tab = b.dataset.value;
    state.filter = "";
    render();
    $(`[data-action="console-tab"][data-value="${b.dataset.value}"]`)?.focus();
  }
  if (action === "console-clear") {
    state.filter = "";
    const view = state.consoleLists[state.page];
    for (const key of ["project", "origin", "status"]) if (key in view) view[key] = "";
    $("#table-filter").value = "";
    document.querySelectorAll("[data-console-filter]").forEach(s => { s.value = ""; });
    paintConsoleList();
    $("#table-filter").focus();
  }
  if (action === "console-compare") {
    const items = state.environments.items.filter(e => e.source_eligibility?.usable !== false);
    if (!items.length) { navigate("environments"); return; }
    if (items.length === 1) { compareEnvironment(items[0].id); return; }
    showDetail("Choose an environment", "New comparison", `<div class="console-choices">${items.map(e =>
      button(`<span><strong>${esc(e.name)}</strong><small>${e.counts.dev} development tasks · ${esc(e.evidence_kind)}</small></span>${icon("arrow")}`,
        "env-compare", `data-id="${esc(e.id)}"`, "console-choice")).join("")}</div>`);
  }
}
