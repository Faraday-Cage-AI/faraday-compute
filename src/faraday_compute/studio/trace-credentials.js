"use strict";

function traceFieldLabels(fields) {
  return fields
    .map(
      (name) =>
        ({
          input: "Requests",
          output: "Replies",
          calls: "Tool calls",
          outcomes: "Later outcomes",
        })[name] || name,
    )
    .join(", ");
}

function traceCredentialsPanel() {
  const rows = state.traceCredentials.items
    .map(
      (r) =>
        `<tr><td><button class="row-button" data-action="trace-key-open" data-id="${esc(r.id)}">${esc(r.name)}</button><small class="subtext">${esc(r.capture.project)} / ${esc(r.capture.workflow)}</small></td><td>${badge(r.status)}<small class="subtext">${r.capture.consent ? esc(traceFieldLabels(r.capture.consent.fields)) : "Metadata only"}</small></td><td>${r.used} / ${r.max_records}<small class="subtext">${r.records_per_minute} per minute</small></td><td>${date(r.expires_at)}</td><td>${button("Manage", "trace-key-open", `data-id="${esc(r.id)}"`, "text-button")}</td></tr>`,
    )
    .join("");
  return panel(
    "Application access",
    '<div class="panel-body"><p class="muted">Give each service its own expiring credential. It can submit traces and permitted outcomes for one workflow; it cannot read, review, train or deploy.</p>' +
      (state.traceCredentials.errors.length
        ? '<p class="alert-box">A credential policy failed integrity checks. The operator must inspect and revoke the affected credential.</p>'
        : "") +
      (rows
        ? ""
        : "<p>No application credentials yet. Start with metadata and add content only after a data review.</p>") +
      "</div>" +
      (rows
        ? `<div class="table-wrap"><table><thead><tr><th>Application</th><th>Access</th><th>Captured records</th><th>Expires</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>`
        : ""),
    button("Add application", "trace-key-create"),
  );
}

function newTraceCredential() {
  const requestId = crypto.randomUUID();
  openForm(
    "Connect an application",
    "Choose what this service may send. The credential cannot access other workflows or read stored data.",
    [
      slugField("name", "Application name"),
      slugField("project", "Project"),
      slugField("workflow", "Workflow"),
      {
        name: "source_kind",
        label: "Source",
        options: ["application", "code", "erp", "inference"],
        value: "code",
        required: true,
      },
      {
        name: "source_ref",
        label: "Service reference",
        placeholder: "order-service",
        maxLength: 1000,
        required: true,
        hint: "A stable service name. Keep individual request IDs in trace metadata.",
      },
      {
        name: "evidence_kind",
        label: "Data origin",
        options: [
          { value: "", label: "Choose data origin" },
          "synthetic",
          "customer",
        ],
        value: "",
        required: true,
      },
      {
        name: "expires_in_hours",
        label: "Expires after (hours)",
        type: "number",
        value: 24,
        min: 1,
        max: 720,
        required: true,
      },
      {
        name: "max_records",
        label: "Maximum captured records",
        type: "number",
        value: 1000,
        min: 1,
        max: 10000,
        required: true,
      },
      {
        name: "records_per_minute",
        label: "Captured records per minute",
        type: "number",
        value: 60,
        min: 1,
        max: 1000,
        required: true,
      },
      {
        name: "capture_content",
        label: "Allow selected content after a data review",
        type: "checkbox",
      },
      { name: "allow_input", label: "Requests", type: "checkbox" },
      { name: "allow_output", label: "Replies", type: "checkbox" },
      { name: "allow_outcomes", label: "Later outcomes", type: "checkbox" },
      {
        name: "allow_calls",
        label: "Tool arguments and results",
        type: "checkbox",
      },
      {
        name: "retention_days",
        label: "Keep selected content for (days)",
        type: "number",
        value: 1,
        min: 1,
        max: 30,
      },
      {
        name: "rights_ref",
        label: "Data permission reference",
        maxLength: 1000,
      },
      {
        name: "approved_by",
        label: "Data permission approved by",
        value: state.session?.email || "",
        maxLength: 160,
      },
      {
        name: "redaction_ref",
        label: "Redaction review reference",
        maxLength: 1000,
      },
      {
        name: "training",
        label:
          "Permission also covers training and evaluation after human review",
        type: "checkbox",
      },
    ],
    "Create credential",
    async (v) => {
      const capture = Object.fromEntries(
        [
          "project",
          "workflow",
          "source_kind",
          "source_ref",
          "evidence_kind",
        ].map((k) => [k, v[k]]),
      );
      if (v.capture_content) {
        const fields = ["input", "output", "calls", "outcomes"].filter(
          (k) => v[`allow_${k}`],
        );
        if (!fields.length)
          throw new Error(
            "Select at least one content field, or turn content capture off.",
          );
        capture.consent = {
          fields,
          retention_days: v.retention_days,
          redaction_ref: v.redaction_ref,
          policy: {
            tenant: state.workspace.tenant,
            project: v.project,
            principals: [v.approved_by],
            approved_by: v.approved_by,
            rights_ref: v.rights_ref,
            allowed_uses: v.training
              ? ["training", "evaluation"]
              : ["reference"],
          },
        };
      }
      const issued = await post("/v1/trace-credentials", {
        request_id: requestId,
        name: v.name,
        capture,
        expires_in_hours: v.expires_in_hours,
        max_records: v.max_records,
        records_per_minute: v.records_per_minute,
      });
      // Preserve the one-time result even when the separate list refresh fails.
      showIssuedTraceCredential(issued);
      refreshTraceData().catch(() =>
        notify("Credential created. Refresh the list to see its status.", true),
      );
    },
    {
      extra:
        '<p class="method-note">Trace captures and outcomes share the record limits. With content off, records are retained for seven days. A credential does not open a network route. For a company-protected URL, your administrator must also approve machine access. This does not enable a live ERP connection or customer-data rollout.</p>',
    },
  );
  $("#action-form").dataset.traceCredential = "true";
  updateTraceCredentialFields();
}

function replaceTraceCredential(record) {
  const requestId = crypto.randomUUID();
  openForm(
    "Create replacement credential",
    "Keep the same approved capture policy. Update and test your service with the new secret, then revoke the old credential.",
    [
      slugField(
        "name",
        "Application name",
        `${record.name.slice(0, 51)}-replacement`,
      ),
      {
        name: "expires_in_hours",
        label: "Expires after (hours)",
        type: "number",
        value: 24,
        min: 1,
        max: 720,
        required: true,
      },
    ],
    "Create replacement",
    async (v) => {
      const issued = await post("/v1/trace-credentials", {
        request_id: requestId,
        name: v.name,
        capture: record.capture,
        expires_in_hours: v.expires_in_hours,
        max_records: record.max_records,
        records_per_minute: record.records_per_minute,
      });
      showIssuedTraceCredential(issued);
      refreshTraceData().catch(() =>
        notify(
          "Replacement created. Refresh the list to see its status.",
          true,
        ),
      );
    },
    {
      extra: `<p class="method-note">${esc(record.capture.project)} / ${esc(record.capture.workflow)} · ${record.max_records} new records · ${record.records_per_minute} per minute. The old credential remains active until you revoke it.</p>${rawDetails(record.capture, "Capture policy copied to the replacement")}`,
    },
  );
}

function updateTraceCredentialFields() {
  const form = $("#action-form"),
    enabled = form.elements.capture_content.checked;
  for (const name of [
    "allow_input",
    "allow_output",
    "allow_calls",
    "allow_outcomes",
    "retention_days",
    "rights_ref",
    "approved_by",
    "redaction_ref",
    "training",
  ]) {
    const input = form.elements.namedItem(name);
    input.disabled = !enabled;
    input.closest("label").hidden = !enabled;
    input.required =
      enabled &&
      ["retention_days", "rights_ref", "approved_by", "redaction_ref"].includes(
        name,
      );
    const optional = input.closest("label").querySelector(".optional");
    if (optional) optional.hidden = input.required;
  }
}

function credentialSdkExample(record, recover = false) {
  return traceSdkExample(
    record.capture.consent?.fields.includes("outcomes")
      ? "outcomes"
      : record.capture.consent
        ? "tools"
        : "metadata",
    record.capture,
    recover,
  );
}

function credentialConnection(record) {
  return `<h3>Connect your service</h3><ol><li>Install from your Faraday Compute checkout with <code>uv pip install .</code>. Store the credential as <code>FARADAY_TRACE_TOKEN</code> in your service's secret manager.</li><li>Set <code>FARADAY_TRACE_ORIGIN</code> to an approved private HTTPS operator origin. Company browser sign-in does not authenticate an application. Cloudflare-protected origins also need an approved service-access policy and its separate client ID and secret.</li><li>Check the connection from your service before capturing work. The check sends no trace content.</li><li>Wrap application code with the SDK. Check delivery counters before relying on coverage.</li></ol>${button("Check connection", "trace-key-check", "", "primary")}<p class="method-note">${record.capture.consent ? `This policy allows ${esc(traceFieldLabels(record.capture.consent.fields))}. Other selectors are skipped. The example uses a synthetic order; replace the fixture with your approved application code.` : "This policy records timing and outcome only. No application content is selected."}</p>${traceDeliveryChoice("metadata", false, true)}<pre class="code" id="trace-sdk-code">${esc(credentialSdkExample(record))}</pre><div class="button-row">${button("Copy setup code", "trace-key-copy-code")}${button("Download capture policy", "trace-key-download")}</div><p class="hint">Tool decorators attach to the same workload's active observed function. Keep calls sequential and await them before returning; incomplete or overlapping tool captures omit content. Use one client per process and close it at shutdown. Examples still require human review before training.</p>`;
}

function traceConnectionExample(record, fields) {
  const filename = `${record.name}-capture.json`;
  if (fields.language !== "node") {
    const quote = value => "'" + value.replaceAll("'", "'\\''") + "'";
    return `faraday trace check-connection ${quote(filename)}${fields.access
      ? " \\\n  --access-client-id-env CF_ACCESS_CLIENT_ID \\\n  --access-client-secret-env CF_ACCESS_CLIENT_SECRET" : ""}`;
  }
  return `import { readFile } from 'node:fs/promises';
import { checkTraceConnection } from '@faraday-compute/telemetry';

let capture;
try { capture = JSON.parse(await readFile(${JSON.stringify(filename)}, 'utf8')); }
catch { console.error('Could not read the downloaded capture policy.'); process.exit(1); }
const result = await checkTraceConnection({
  baseUrl: process.env.FARADAY_TRACE_ORIGIN,
  tokenEnv: 'FARADAY_TRACE_TOKEN', capture,
${fields.access ? `  accessClientIdEnv: 'CF_ACCESS_CLIENT_ID',
  accessClientSecretEnv: 'CF_ACCESS_CLIENT_SECRET',
` : ""}});
console.log(JSON.stringify(result, null, 2));
if (!result.ready) process.exitCode = 1;
`;
}

function showTraceConnection(record, fields = {}) {
  fields = {language: "python", access: !!state.session, ...fields};
  state.selected = {type: "trace-connection", record, fields};
  const node = fields.language === "node";
  showDetail("Check from your service", "APPLICATION CONNECTION",
    `<p>Check the network route, application credential, capture policy and available allowance before sending traces.</p><div class="trace-setup-steps"><div><span>01</span><strong>Save the policy</strong><p>Download this application's approved capture policy.</p></div><div><span>02</span><strong>Set the environment</strong><p>Use the service's origin and scoped credential.</p></div><div><span>03</span><strong>Run the check</strong><p>Run beside your application, using its network and secrets.</p></div></div><div class="button-row" role="group" aria-label="Connection check language">${button("Python CLI", "trace-key-check-language", 'data-language="python" aria-pressed="' + !node + '"', node ? "secondary" : "primary")}${button("Node.js", "trace-key-check-language", 'data-language="node" aria-pressed="' + node + '"', node ? "primary" : "secondary")}${button("Company access headers: " + (fields.access ? "on" : "off"), "trace-key-check-access", `aria-pressed="${fields.access}"`)}</div><p class="hint">Set <code>FARADAY_TRACE_ORIGIN</code> and <code>FARADAY_TRACE_TOKEN</code> in the service environment. ${fields.access ? 'Also set <code>CF_ACCESS_CLIENT_ID</code> and <code>CF_ACCESS_CLIENT_SECRET</code> for an already approved machine-access policy.' : 'Turn on company access headers if the operator requires separate service credentials.'} Keep secrets out of browser code.</p><p class="hint">${node ? 'Install <code>npm install /path/to/faraday-compute/packages/telemetry-node</code>. Save the code as <code>check-connection.mjs</code>, then run <code>node check-connection.mjs</code>.' : 'Install from the checkout with <code>uv pip install .</code>, then run the command below.'} Upgrade the operator first if it lacks the check route.</p><pre class="code" id="trace-connection-code">${esc(traceConnectionExample(record, fields))}</pre><div class="button-row">${button("Download capture policy", "trace-key-download")}${button(node ? "Copy Node check" : "Copy check command", "trace-key-check-copy", "", "primary")}${button("Back to application", "trace-key-check-back", "", "text-button")}</div><h3>Read the result</h3><p><code>ready: true</code> means the connection and exact policy matched, with capacity at the check time. The receipt includes expiry and remaining captures. Other results explain what to fix. An unsuccessful check exits with code 1.</p><p class="method-note">One read only. No trace, model call, permission grant or capacity reservation. This does not prove future delivery, source permissions or full instrumentation coverage. Check delivery counters and the inbox after enabling capture.</p>`);
}

function showIssuedTraceCredential(issued) {
  const { token, ...record } = issued;
  state.selected = { type: "trace-credential", record };
  showDetail(
    "Save your application credential",
    "APPLICATION ACCESS",
    `<p>This is the only time the secret is shown. Store it before closing. The server keeps a hash; it cannot recover the secret.</p><label>Application credential<input id="trace-key-secret" type="password" readonly autocomplete="off" /></label>${button("Copy credential", "trace-key-copy-secret")}<p class="hint">Expires ${esc(timestamp(record.expires_at))}. Can submit up to ${record.max_records} records (traces and outcomes) for ${esc(record.capture.project)} / ${esc(record.capture.workflow)}.</p>${credentialConnection(record)}`,
  );
  $("#trace-key-secret").value = token;
}

async function showTraceCredential(id) {
  const record = await api(`/v1/trace-credentials/${id}`);
  state.selected = { type: "trace-credential", record };
  showDetail(
    record.name,
    "APPLICATION ACCESS",
    `<div class="detail-badges">${badge(record.status)} ${badge(record.capture.evidence_kind)}</div>${kv(
      [
        [
          "Workflow",
          esc(`${record.capture.project} / ${record.capture.workflow}`),
        ],
        [
          "Content",
          esc(
            record.capture.consent
              ? traceFieldLabels(record.capture.consent.fields)
              : "Metadata only",
          ),
        ],
        ["Expires", esc(timestamp(record.expires_at))],
        ["Captured", `${record.used} / ${record.max_records}`],
        [
          "Last used",
          record.last_used_at
            ? esc(timestamp(record.last_used_at))
            : "Not used yet",
        ],
        ["Created by", esc(record.created_by)],
      ],
    )}<div class="button-row">${button("Create replacement", "trace-key-replace")}${["active", "exhausted"].includes(record.status) ? button("Revoke credential", "trace-key-revoke", "", "text-button") : ""}</div><p class="hint">Secrets cannot be retrieved. Create and test a replacement, update your service, then revoke the old credential. Revocation stops new captures; it does not delete existing records.</p>${credentialConnection(record)}${rawDetails(record.capture, "Approved capture policy")}${rawDetails(record.events, "Credential history")}`,
  );
}

async function traceCredentialAction(action, b) {
  if (action === "trace-key-check") showTraceConnection(state.selected.record);
  if (action === "trace-key-check-language")
    showTraceConnection(state.selected.record, {...state.selected.fields, language: b.dataset.language});
  if (action === "trace-key-check-access")
    showTraceConnection(state.selected.record, {...state.selected.fields, access: !state.selected.fields.access});
  if (action === "trace-key-check-copy") {
    await navigator.clipboard.writeText(traceConnectionExample(state.selected.record, state.selected.fields));
    notify("Connection check copied. Run it from your service environment.");
  }
  if (action === "trace-key-check-back") await showTraceCredential(state.selected.record.id);
  if (action === "trace-key-create") newTraceCredential();
  if (action === "trace-key-open") await showTraceCredential(b.dataset.id);
  if (action === "trace-key-replace")
    replaceTraceCredential(state.selected.record);
  if (action === "trace-key-copy-secret") {
    const input = $("#trace-key-secret");
    if (!input?.value)
      throw new Error(
        "The secret is no longer available. Create a replacement.",
      );
    await navigator.clipboard.writeText(input.value);
    notify("Credential copied. Store it in your service's secret manager.");
  }
  if (action === "trace-key-copy-code") {
    await navigator.clipboard.writeText(
      credentialSdkExample(state.selected.record, traceSdkRecover()),
    );
    notify("Setup code copied. It contains no credential secret.");
  }
  if (action === "trace-key-download")
    saveBlob(
      new Blob([json(state.selected.record.capture)], {
        type: "application/json",
      }),
      `${state.selected.record.name}-capture.json`,
    );
  if (action === "trace-key-revoke") {
    const record = state.selected.record;
    openForm(
      "Revoke application credential",
      `Stop ${record.name} from submitting new traces. In-flight captures that committed first and existing stored records remain.`,
      [],
      "Revoke credential",
      async () => {
        await post(`/v1/trace-credentials/${record.id}/revoke`);
        await refreshTraceData();
        await showTraceCredential(record.id);
        notify("Credential revoked.");
      },
      { danger: true },
    );
  }
}
