import http from 'node:http';
import https from 'node:https';
import { capturePolicy, policyDigest } from './contract.js';
import { requestConfiguration } from './transport.js';

const messages = {
  ready: 'Connection and capture policy checked. The application has capacity now.',
  invalid_configuration: 'Check the policy file, operator origin and credential environment variables.',
  redirected: 'The origin redirected the check. Verify approved machine access; no redirect was followed.',
  not_authorized: 'Access was not accepted. Check the application credential, its expiry/revocation and any service-access credentials.',
  not_supported: 'The connection-check route was not found. Check the origin and upgrade the operator.',
  temporarily_unavailable: 'The operator or access gateway is temporarily unavailable. Try the check again later.',
  invalid_response: 'The origin did not return a valid Faraday access receipt. Check the origin and operator version.',
  network_error: 'Could not complete the connection. Check DNS, TLS, the approved network route and operator health.',
  policy_mismatch: 'The local policy does not match this credential. Download its approved capture policy from Studio.',
  exhausted: 'This credential has no captures remaining. Ask the operator to review or replace it.',
  rate_limited: "The credential's current minute allowance is full. Wait for the reported retry time, then check again.",
};
const result = (code, access) => ({ ready: code === 'ready', code, message: messages[code], ...(access ? { access } : {}) });
const keys = ['kind', 'version', 'credential_id', 'policy_sha256', 'checked_at', 'expires_at',
  'records_remaining', 'records_per_minute', 'minute_remaining', 'retry_after_seconds'];
const integer = (v, min, max) => Number.isSafeInteger(v) && v >= min && v <= max;
const timestamp = value => typeof value === 'string' && value.length <= 40 &&
  /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(value) && Number.isFinite(Date.parse(value));

function receipt(body, expected) {
  let access;
  try { access = JSON.parse(body); } catch { return result('invalid_response'); }
  if (!access || typeof access !== 'object' || Object.keys(access).length !== keys.length ||
      Object.keys(access).some(key => !keys.includes(key)) || access.kind !== 'faraday_trace_access' ||
      access.version !== 1 || typeof access.credential_id !== 'string' ||
      !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(access.credential_id) ||
      typeof access.policy_sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(access.policy_sha256) ||
      !timestamp(access.checked_at) || !timestamp(access.expires_at) ||
      Date.parse(access.expires_at) <= Date.parse(access.checked_at) ||
      !integer(access.records_remaining, 0, 10000) || !integer(access.records_per_minute, 1, 1000) ||
      !integer(access.minute_remaining, 0, access.records_per_minute) ||
      !integer(access.retry_after_seconds, 0, 60) ||
      (access.minute_remaining === 0) !== (access.retry_after_seconds > 0)) return result('invalid_response');
  if (access.policy_sha256 !== expected) return result('policy_mismatch', access);
  if (!access.records_remaining) return result('exhausted', access);
  if (!access.minute_remaining) return result('rate_limited', access);
  return result('ready', access);
}

/** One explicit GET from the service host. No export queue, payload, retry or access grant. */
export async function checkTraceConnection({ baseUrl, capture, tokenEnv = 'FARADAY_TRACE_TOKEN',
  timeoutMillis = 2000, accessClientIdEnv, accessClientSecretEnv } = {}) {
  let origin, headers, expected;
  try {
    if (!integer(timeoutMillis, 100, 10000)) throw new TypeError();
    expected = policyDigest(capturePolicy(capture));
    ({ origin, headers } = requestConfiguration(baseUrl, tokenEnv, accessClientIdEnv, accessClientSecretEnv));
  } catch { return result('invalid_configuration'); }
  const send = origin.protocol === 'https:' ? https.request : http.request;
  return new Promise(resolve => {
    let timer, request, finished = false;
    const finish = value => {
      if (finished) return;
      finished = true; clearTimeout(timer); request?.destroy(); resolve(value);
    };
    request = send(new URL('/v1/trace-credentials/self', origin), {
      method: 'GET', headers: { ...headers, Accept: 'application/json', 'Cache-Control': 'no-store' },
      agent: false, rejectUnauthorized: true,
    }, response => {
      const status = response.statusCode;
      if (status !== 200) {
        response.destroy(); // No upstream error body or redirect is read.
        return finish(result(status >= 300 && status <= 399 ? 'redirected' :
          status === 401 || status === 403 ? 'not_authorized' : status === 404 ? 'not_supported' :
          status === 429 || status >= 500 && status <= 599 ? 'temporarily_unavailable' : 'invalid_response'));
      }
      if (!/^application\/json(?:;|$)/i.test(response.headers['content-type'] ?? '')) {
        response.destroy(); return finish(result('invalid_response'));
      }
      const chunks = []; let bytes = 0;
      response.on('data', chunk => {
        bytes += chunk.length;
        if (bytes > 8192) { finish(result('invalid_response')); response.destroy(); }
        else chunks.push(chunk);
      });
      response.on('end', () => finish(receipt(Buffer.concat(chunks).toString('utf8'), expected)));
      response.on('error', () => finish(result('network_error')));
      response.on('aborted', () => finish(result('network_error')));
    });
    request.on('error', () => finish(result('network_error')));
    timer = setTimeout(() => finish(result('network_error')), timeoutMillis);
    request.end();
  }).catch(() => result('network_error'));
}
