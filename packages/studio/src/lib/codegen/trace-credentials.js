// @ts-check

import { traceSdkExample } from "./trace-sdk.js";

/**
 * Application credential record as returned by `/v1/trace-credentials`. Only the
 * fields the generators read are typed.
 *
 * @typedef {{ name: string, capture: import("./trace-sdk.js").TraceCapturePolicy } & Record<string, unknown>} TraceCredentialRecord
 */

/**
 * Options for the connection check example.
 *
 * @typedef {object} TraceConnectionFields
 * @property {string} [language] `"node"` for the Node.js check; any other value gives the Python CLI command.
 * @property {boolean} [access] Pass Cloudflare Access service credentials from the environment.
 */

/**
 * Builds the Python SDK setup that matches a credential's capture policy.
 *
 * @param {TraceCredentialRecord} record Credential whose policy is embedded inline.
 * @param {boolean} [recover] Add a local outbox so pending captures survive a restart.
 * @returns {string} Python source.
 */
export function credentialSdkExample(record, recover = false) {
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

/**
 * Builds the connection check a service runs beside its downloaded capture policy
 * (`<record.name>-capture.json`).
 *
 * @param {TraceCredentialRecord} record Credential being checked.
 * @param {TraceConnectionFields} fields Language and service-access choice.
 * @returns {string} A shell command (Python CLI) or an ES module (Node.js).
 */
export function traceConnectionExample(record, fields) {
    const filename = `${record.name}-capture.json`;
    if (fields.language !== "node") {
        const quote = (/** @type {string} */ value) =>
            "'" + value.replaceAll("'", "'\\''") + "'";
        return `faraday trace check-connection ${quote(filename)}${
            fields.access
                ? " \\\n  --access-client-id-env CF_ACCESS_CLIENT_ID \\\n  --access-client-secret-env CF_ACCESS_CLIENT_SECRET"
                : ""
        }`;
    }
    return `import { readFile } from 'node:fs/promises';
import { checkTraceConnection } from '@faraday-compute/telemetry';

let capture;
try { capture = JSON.parse(await readFile(${JSON.stringify(filename)}, 'utf8')); }
catch { console.error('Could not read the downloaded capture policy.'); process.exit(1); }
const result = await checkTraceConnection({
  baseUrl: process.env.FARADAY_TRACE_ORIGIN,
  tokenEnv: 'FARADAY_TRACE_TOKEN', capture,
${
    fields.access
        ? `  accessClientIdEnv: 'CF_ACCESS_CLIENT_ID',
  accessClientSecretEnv: 'CF_ACCESS_CLIENT_SECRET',
`
        : ""
}});
console.log(JSON.stringify(result, null, 2));
if (!result.ready) process.exitCode = 1;
`;
}
