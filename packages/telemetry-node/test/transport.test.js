import assert from 'node:assert/strict';
import https from 'node:https';
import { test } from 'node:test';
import { once } from 'node:events';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';

const exec = promisify(execFile);

test('HTTPS verifies certificates and sends Cloudflare headers only when selected', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'faraday-node-tls-'));
  t.after(() => rm(dir, { recursive: true, force: true }));
  const certPath = join(dir, 'cert.pem'), keyPath = join(dir, 'key.pem');
  await exec('openssl', ['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', keyPath,
    '-out', certPath, '-days', '1', '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1,DNS:localhost']);
  const requests = [];
  const server = https.createServer({ cert: await readFile(certPath), key: await readFile(keyPath) }, (req, res) => {
    requests.push(req.headers); req.resume(); res.writeHead(201, { 'Content-Type': 'application/json' }).end('{}');
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(() => new Promise(resolve => { server.close(resolve); server.closeAllConnections(); }));
  const source = `
import { FaradaySpanExporter } from './src/index.js';
const exporter = new FaradaySpanExporter({ baseUrl: process.env.TEST_ORIGIN, maxAttempts: 1,
  capture: { project: 'synthetic', workflow: 'review', evidence_kind: 'synthetic', source_ref: 'synthetic:tls' },
  selection: { instrumentation_scope: 'synthetic', span_names: ['review'] },
  ...(process.env.SELECT_ACCESS === 'yes' ? {
    accessClientIdEnv: 'TEST_ACCESS_ID', accessClientSecretEnv: 'TEST_ACCESS_SECRET' } : {}) });
const span = { name: 'review', instrumentationScope: { name: 'synthetic' },
  spanContext: () => ({ traceId: '1'.repeat(32), spanId: '2'.repeat(16), traceFlags: 1 }),
  startTime: [1, 0], endTime: [2, 0], ended: true, status: { code: 0 } };
const result = await new Promise(resolve => exporter.export([span], resolve));
await exporter.shutdown(); console.log(JSON.stringify({ code: result.code, error: result.error?.message }));
`;
  const env = { ...process.env, TEST_ORIGIN: `https://127.0.0.1:${server.address().port}`,
    FARADAY_TRACE_TOKEN: 'synthetic-scoped-token-for-https-fixture',
    TEST_ACCESS_ID: 'synthetic-client-id', TEST_ACCESS_SECRET: 'synthetic-client-secret' };
  // Explicit rejectUnauthorized must resist this global override.
  const denied = await exec(process.execPath, ['--input-type=module', '-e', source], {
    env: { ...env, NODE_EXTRA_CA_CERTS: '', NODE_TLS_REJECT_UNAUTHORIZED: '0', SELECT_ACCESS: 'yes' }, timeout: 5000 });
  assert.deepEqual(JSON.parse(denied.stdout), { code: 1, error: 'Trace delivery was not confirmed' });
  assert.equal(requests.length, 0);
  for (const selected of ['no', 'yes']) {
    const accepted = await exec(process.execPath, ['--input-type=module', '-e', source], {
      env: { ...env, NODE_EXTRA_CA_CERTS: certPath, NODE_TLS_REJECT_UNAUTHORIZED: '1', SELECT_ACCESS: selected }, timeout: 5000 });
    assert.deepEqual(JSON.parse(accepted.stdout), { code: 0 });
  }
  assert.equal(requests.length, 2);
  assert.equal(requests[0]['cf-access-client-id'], undefined);
  assert.equal(requests[0]['cf-access-client-secret'], undefined);
  assert.equal(requests[1]['cf-access-client-id'], env.TEST_ACCESS_ID);
  assert.equal(requests[1]['cf-access-client-secret'], env.TEST_ACCESS_SECRET);
  assert.ok(requests.every(r => r.authorization === 'Bearer ' + env.FARADAY_TRACE_TOKEN));
});
