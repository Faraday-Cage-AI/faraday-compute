"use strict";

const apiExampleRoutes = [
  {
    key: "trace",
    label: "Capture a trace",
    path: "/v1/traces",
    file: "trace-request.json",
    next: "A pending trace appears in Trace inbox. Review it before using it for training.",
  },
  {
    key: "outcome",
    label: "Attach an outcome",
    path: "/v1/trace-outcomes",
    file: "outcome-request.json",
    next: "Send the request + tools trace first. This outcome uses that trace’s ID and shares its expiry. A later result does not change the training answer.",
  },
  {
    key: "source",
    label: "Import data",
    path: "/v1/data/imports",
    file: "source-request.json",
    next: "The source appears in Data. Choose the input, answer and grouping fields to prepare a dataset.",
  },
  {
    key: "environment",
    label: "Import eval tasks",
    path: "/v1/environments/imports",
    file: "environment-request.json",
    next: "The environment appears with one task per split. Verify its recorded steps in Environments. Three tasks test the import flow; they do not measure model quality.",
  },
];

function apiExampleSession() {
  return (state.apiExample ||= {
    route: "trace",
    variants: {},
    access: false,
    timingId: crypto.randomUUID(),
    traceId: crypto.randomUUID(),
    outcomeId: crypto.randomUUID(),
    observedAt: new Date().toISOString(),
  });
}

function apiRequestExample() {
  if (!state.workspace || !Object.keys(state.apiPaths).length) return null;
  const session = apiExampleSession();
  const route = apiExampleRoutes.find((item) => item.key === session.route);
  if (!route) return null;
  const operation = state.apiPaths[route.path]?.post;
  const media = operation?.requestBody?.content?.["application/json"];
  const variants = Object.entries(media?.examples || {});
  const [variant, sample] =
    variants.find(([key]) => key === session.variants[route.key]) ||
    variants[0] ||
    [];
  if (!sample?.value) return null;
  const payload = JSON.parse(JSON.stringify(sample.value));
  if (route.key === "trace")
    payload.trace_id = payload.consent ? session.traceId : session.timingId;
  if (route.key === "outcome") {
    payload.trace_id = session.traceId;
    payload.outcome_id = session.outcomeId;
    payload.observed_at = session.observedAt;
  }
  const policy = payload.consent?.policy || payload.policy;
  if (policy) policy.tenant = state.workspace.tenant;
  const application = operation["x-faraday-credential"] === "application";
  const token = application ? "FARADAY_TRACE_TOKEN" : "FARADAY_API_TOKEN";
  // Only fixed routes/filenames and literal environment-variable names enter shell code.
  // Do not interpolate workspace values, payloads, tokens or the browser session.
  const setup = [
    ': "${FARADAY_API_ORIGIN:?Set an approved HTTPS API origin}"',
    `: "\$\{${token}:?Set the approved ${application ? "application" : "operator"} token}"`,
    ...(session.access
      ? [
          ': "${CF_ACCESS_CLIENT_ID:?Set the approved service token ID}"',
          ': "${CF_ACCESS_CLIENT_SECRET:?Set the approved service token secret}"',
        ]
      : []),
  ];
  const command = [
    'curl --disable --proto "=https" --fail-with-body --silent --show-error --max-time 10',
    `  --request POST "\$\{FARADAY_API_ORIGIN%/\}${route.path}"`,
    `  --header "Authorization: Bearer $${token}"`,
    '  --header "Content-Type: application/json"',
    '  --write-out "\\nHTTP %{http_code}\\n"',
    ...(session.access
      ? [
          '  --header "CF-Access-Client-Id: $CF_ACCESS_CLIENT_ID"',
          '  --header "CF-Access-Client-Secret: $CF_ACCESS_CLIENT_SECRET"',
        ]
      : []),
    `  --data-binary @${route.file}`,
  ].join(" \\\n");
  const schemaName = media.schema?.$ref?.split("/").pop();
  return {
    route,
    variant,
    sample,
    variants,
    payload,
    operation,
    application,
    required: state.schemas[schemaName]?.required || [],
    curl: `# Download ${route.file} below. Run from its folder.\n${setup.join("\n")}\n\n${command}`,
  };
}

function apiExamplesPanel() {
  return `<section id="api-examples" class="api-examples" aria-labelledby="api-examples-title">${apiExamplesContent()}</section>`;
}

function apiExamplesContent() {
  const header = `<div class="api-examples-heading"><div><span class="eyebrow">BUILD YOUR INTEGRATION</span><h2 id="api-examples-title">Start with a working request.</h2><p>Choose a task. Download the JSON, then copy the command.</p></div><span class="api-example-tag">Synthetic examples</span></div>`;
  const item = apiRequestExample();
  if (!item)
    return `${header}<p class="method-note">${state.workspace ? "Refresh this workspace to load request examples from the API." : "Connect to load this instance’s API examples."}</p>${state.workspace ? '<a class="secondary" href="/docs" target="_blank" rel="noreferrer">Open API reference ↗</a>' : button("Connect", "connect")}`;
  const {
    route,
    variants,
    variant,
    sample,
    payload,
    operation,
    required,
    application,
    curl,
  } = item;
  const session = apiExampleSession();
  const navigation = apiExampleRoutes
    .map(
      (entry, index) =>
        `<button id="api-example-route-${entry.key}" class="api-example-route" data-action="api-example-route" data-key="${entry.key}" aria-pressed="${entry.key === route.key}"><span>0${index + 1}</span><strong>${entry.label}</strong></button>`,
    )
    .join("");
  const options =
    variants.length > 1
      ? `<div class="api-example-variants" aria-label="Example type">${variants.map(([key, example]) => `<button id="api-example-variant-${esc(key)}" class="secondary small" data-action="api-example-variant" data-key="${esc(key)}" aria-pressed="${key === variant}">${esc(key === "workflow" ? "Request + tools" : example.summary)}</button>`).join("")}</div>`
      : "";
  const kb = operation["x-faraday-max-body-bytes"] / 1024;
  return `${header}<div class="api-example-routes" aria-label="API task">${navigation}</div>
    <div class="api-example-body"><div class="api-example-guide"><div class="api-example-endpoint"><span>POST</span><code>${route.path}</code></div>${options}<p>${esc(sample.description)}</p>
    <dl class="api-example-facts"><div><dt>Credential</dt><dd>${application ? "Scoped application token" : "Operator token"}</dd></div><div><dt>Request limit</dt><dd>${kb >= 1024 ? `${kb / 1024} MiB` : `${kb} KiB`}</dd></div><div><dt>Tenant</dt><dd>${esc(state.workspace.tenant)}</dd></div></dl>
    <p class="hint">${application ? "Match the application’s approved policy to this synthetic example. The token cannot browse records or import datasets." : "This operation needs operator access. An application capture token cannot import data."} Company sign-in in this browser does not sign in a script.</p>
    <div class="api-example-next"><strong>After you send it</strong><p>${esc(route.key === "trace" && !payload.consent ? "Timing metadata appears in Trace inbox. No content or later outcomes are accepted for this example." : route.next)}</p></div>
    <details><summary>Required fields & responses</summary><p class="hint">${required.map((field) => `<code>${esc(field)}</code>`).join(", ")}</p><p class="hint">201: saved. 401/403: check identity and permission. 413: reduce request size. 422: check the fields. ${application ? "409: inspect conflicting evidence. 429: honor Retry-After. " : ""}${route.key === "outcome" ? "404: send the original trace first. " : ""}Full nested fields and constraints are in the <a href="/docs" target="_blank" rel="noreferrer">API reference</a>.</p></details>
    ${application ? '<p class="hint">IDs and observation time stay fixed in this tab for safe retries. Use new IDs for new evidence. Disconnecting or reloading starts a new example.</p>' : ""}</div>
    <div class="api-example-request"><div class="code-header"><h3>${route.file}</h3><div class="api-example-actions">${button("Copy JSON", "api-example-json", "", "text-button")}${button("Download JSON", "api-example-download", "", "secondary small")}</div></div><pre class="code" id="api-example-json">${esc(json(payload))}</pre>
    <div class="code-header"><h3>Send from your terminal</h3>${button("Copy cURL", "api-example-curl", "", "text-button")}</div><button id="api-example-access" class="secondary small" data-action="api-example-access" aria-pressed="${session.access}">Cloudflare service headers: ${session.access ? "on" : "off"}</button><p class="hint">Use an approved HTTPS machine route. For Cloudflare Access, enable these headers only with an approved Service Auth policy and service token.</p><pre class="code api-example-curl" id="api-example-curl">${esc(curl)}</pre></div></div>
    <p class="api-example-footer">Copying or downloading does not submit a request. Permission fields describe the synthetic fixture; review rights and retention before using company data.</p>`;
}

async function apiExampleAction(action, buttonElement) {
  const item = apiRequestExample();
  if (!item) throw new Error("Connect and refresh to load API examples.");
  const session = apiExampleSession();
  const key = buttonElement.dataset.key;
  if (action === "api-example-json") {
    await navigator.clipboard.writeText(json(item.payload) + "\n");
    notify("Request JSON copied. Nothing submitted.");
    return;
  }
  if (action === "api-example-curl") {
    await navigator.clipboard.writeText(item.curl);
    notify("cURL copied. Download the matching JSON before running it.");
    return;
  }
  if (action === "api-example-download") {
    saveBlob(
      new Blob([json(item.payload) + "\n"], { type: "application/json" }),
      item.route.file,
    );
    notify("Request JSON downloaded. Nothing submitted.");
    return;
  }
  if (
    action === "api-example-route" &&
    apiExampleRoutes.some((route) => route.key === key)
  )
    session.route = key;
  else if (
    action === "api-example-variant" &&
    item.variants.some(([variant]) => variant === key)
  )
    session.variants[item.route.key] = key;
  else if (action === "api-example-access") session.access = !session.access;
  else return;
  const focusId = buttonElement.id;
  $("#api-examples").innerHTML = apiExamplesContent();
  document.getElementById(focusId)?.focus();
}
