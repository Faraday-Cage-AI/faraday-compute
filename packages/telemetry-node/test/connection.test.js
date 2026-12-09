import assert from 'node:assert/strict';
import http from 'node:http';
import https from 'node:https';
import { once } from 'node:events';
import { test } from 'node:test';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { checkTraceConnection } from '../src/index.js';
import { capturePolicy, policyDigest } from '../src/contract.js';

const exec = promisify(execFile);
const capture = { project: 'synthetic', workflow: 'review', evidence_kind: 'synthetic', source_ref: 'synthetic:connection' };
const receipt = () => ({ kind: 'faraday_trace_access', version: 1,
  credential_id: '00000000-0000-0000-0000-000000000001', policy_sha256: policyDigest(capturePolicy(capture)),
  checked_at: '2026-12-09T20:00:00Z', expires_at: '2026-12-09T21:00:00Z',
  records_remaining: 10, records_per_minute: 60, minute_remaining: 60, retry_after_seconds: 0 });
process.env.FARADAY_TRACE_TOKEN = 'synthetic-connection-token-123456789';

async function server(t, handler, tls) {
  const instance = tls ? https.createServer(tls, handler) : http.createServer(handler);
  instance.listen(0, '127.0.0.1'); await once(instance, 'listening');
  t.after(() => new Promise(resolve => { instance.close(resolve); instance.closeAllConnections(); }));
  return `${tls ? 'https' : 'http'}://127.0.0.1:${instance.address().port}`;
}

test('check is one GET with no body and reads only its bounded access receipt', async t => {
  const calls = []; let saved = receipt();
  const baseUrl = await server(t, (req, res) => {
    calls.push({ path: req.url, method: req.method, length: req.headers['content-length'], auth: req.headers.authorization });
    res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(saved));
  });
  assert.equal((await checkTraceConnection({ baseUrl, capture })).code, 'ready');
  assert.deepEqual(calls, [{ path: '/v1/trace-credentials/self', method: 'GET', length: undefined,
    auth: 'Bearer ' + process.env.FARADAY_TRACE_TOKEN }]);
  assert.equal((await checkTraceConnection({ baseUrl, capture: { ...capture, workflow: 'different' } })).code, 'policy_mismatch');
  saved = { ...saved, minute_remaining: 0, retry_after_seconds: 42 };
  assert.equal((await checkTraceConnection({ baseUrl, capture })).code, 'rate_limited');
  saved.records_remaining = 0;
  assert.equal((await checkTraceConnection({ baseUrl, capture })).code, 'exhausted');
  assert.equal(calls.length, 4);
});

test('redirects and failed responses are never followed, retried or echoed', async t => {
  let status = 302, calls = 0;
  const baseUrl = await server(t, (req, res) => {
    calls++; assert.equal(req.url, '/v1/trace-credentials/self');
    res.writeHead(status, { Location: '/must-not-follow/PRIVATE', 'Content-Type': 'text/html' }).end('PRIVATE-UPSTREAM');
  });
  for (const [value, expected] of [[302, 'redirected'], [401, 'not_authorized'], [403, 'not_authorized'],
    [404, 'not_supported'], [429, 'temporarily_unavailable'], [503, 'temporarily_unavailable']]) {
    status = value; const before = calls;
    const result = await checkTraceConnection({ baseUrl, capture });
    assert.equal(result.code, expected); assert.equal(result.ready, false);
    assert.equal(calls, before + 1); assert.ok(!JSON.stringify(result).includes('PRIVATE'));
  }
});

test('malformed or oversized receipts and missing configuration fail closed', async t => {
  let contentType = 'application/json', body = JSON.stringify(receipt()), calls = 0;
  const baseUrl = await server(t, (_req, res) => {
    calls++; res.writeHead(200, { 'Content-Type': contentType }).end(body);
  });
  for (const invalid of ['PRIVATE-MALFORMED', 'x'.repeat(8193), JSON.stringify({ ...receipt(), unexpected: 'PRIVATE' }),
    JSON.stringify({ ...receipt(), records_remaining: true }), JSON.stringify({ ...receipt(), version: 2 }),
    JSON.stringify({ ...receipt(), expires_at: receipt().checked_at })]) {
    body = invalid;
    const result = await checkTraceConnection({ baseUrl, capture });
    assert.equal(result.code, 'invalid_response'); assert.ok(!JSON.stringify(result).includes('PRIVATE'));
  }
  contentType = 'text/html'; body = JSON.stringify(receipt());
  assert.equal((await checkTraceConnection({ baseUrl, capture })).code, 'invalid_response');
  const before = calls;
  assert.equal((await checkTraceConnection({ baseUrl, capture, tokenEnv: 'MISSING_FARADAY_FIXTURE_TOKEN' })).code, 'invalid_configuration');
  assert.equal((await checkTraceConnection({ baseUrl: 'http://private.example', capture })).code, 'invalid_configuration');
  assert.equal(calls, before);
});

test('check times out a stalled response without another request', async t => {
  let calls = 0;
  const baseUrl = await server(t, (_req, res) => { calls++; res.writeHead(200, { 'Content-Type': 'application/json' }); res.write('{'); });
  const result = await checkTraceConnection({ baseUrl, capture, timeoutMillis: 100 });
  assert.equal(result.code, 'network_error'); assert.equal(calls, 1);
});

test('check verifies TLS even under a global override and uses only selected service headers', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'faraday-check-tls-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const certPath = join(dir, 'cert.pem'), keyPath = join(dir, 'key.pem');
  await exec('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', keyPath,
    '-out', certPath, '-days', '1', '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1']);
  const calls = [];
  const baseUrl = await server(t, (req, res) => {
    calls.push(req.headers); res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(receipt()));
  }, { cert: await readFile(certPath), key: await readFile(keyPath) });
  const source = `import { checkTraceConnection } from './src/index.js';
console.log(JSON.stringify(await checkTraceConnection({baseUrl:process.env.TEST_ORIGIN,
capture:${JSON.stringify(capture)}, ...(process.env.SELECT_ACCESS==='yes' ? {
accessClientIdEnv:'TEST_ACCESS_ID',accessClientSecretEnv:'TEST_ACCESS_SECRET'} : {})})));`;
  const env = { ...process.env, TEST_ORIGIN: baseUrl, TEST_ACCESS_ID: 'synthetic-client-id', TEST_ACCESS_SECRET: 'synthetic-client-secret' };
  const run = overrides => exec(process.execPath, ['--input-type=module', '-e', source], { env: { ...env, ...overrides }, timeout: 5000 });
  const denied = await run({ NODE_EXTRA_CA_CERTS: '', NODE_TLS_REJECT_UNAUTHORIZED: '0', SELECT_ACCESS: 'yes' });
  assert.equal(JSON.parse(denied.stdout).code, 'network_error'); assert.equal(calls.length, 0);
  for (const value of ['no', 'yes']) {
    const checked = await run({ NODE_EXTRA_CA_CERTS: certPath, NODE_TLS_REJECT_UNAUTHORIZED: '1', SELECT_ACCESS: value });
    assert.equal(JSON.parse(checked.stdout).code, 'ready');
  }
  assert.equal(calls.length, 2); assert.equal(calls[0]['cf-access-client-secret'], undefined);
  assert.equal(calls[1]['cf-access-client-id'], env.TEST_ACCESS_ID);
  assert.equal(calls[1]['cf-access-client-secret'], env.TEST_ACCESS_SECRET);
});
