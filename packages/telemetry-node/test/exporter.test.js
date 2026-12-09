import assert from 'node:assert/strict';
import http from 'node:http';
import { test } from 'node:test';
import { once } from 'node:events';
import { ROOT_CONTEXT, trace, SpanStatusCode } from '@opentelemetry/api';
import { TracerProvider, BatchSpanProcessor, SimpleSpanProcessor, InMemorySpanExporter, AlwaysOffSampler } from '@opentelemetry/sdk-trace';
import { FaradaySpanExporter } from '../src/index.js';

const TOKEN = 'synthetic-token-for-node-transport-tests-only';
process.env.TEST_NODE_CAPTURE_TOKEN = TOKEN;
const capture = (fields = []) => ({
  project: 'synthetic', workflow: 'shipment-review', evidence_kind: 'synthetic',
  source_kind: 'code', source_ref: 'synthetic:order-service', code_revision: 'fixture-revision',
  ...(fields.length ? { consent: { fields, retention_days: 1, redaction_ref: 'Synthetic fixture',
    policy: { tenant: 'demo', project: 'synthetic', principals: ['operator'],
      approved_by: 'fixture-owner', rights_ref: 'Synthetic fixture', allowed_uses: ['training', 'evaluation'] } } } : {}),
});
const selection = { instrumentation_scope: 'synthetic.orders', span_names: ['orders.review', 'inventory.read'] };
const textSelection = { ...selection, input_attribute: 'approved.input', output_attribute: 'approved.output' };
const context = { traceId: '00000000000000000000000000000001', spanId: '0000000000000002', traceFlags: 1 };
const span = (changes = {}) => ({ name: 'orders.review', instrumentationScope: { name: 'synthetic.orders' },
  spanContext: () => context, startTime: [1, 0], endTime: [1, 123000000], ended: true, status: { code: 0 }, ...changes });
const exported = (target, spans) => new Promise(resolve => target.export(spans, resolve));
const noContent = () => {
  const value = span();
  for (const key of ['attributes', 'events', 'resource', 'links'])
    Object.defineProperty(value, key, { get() { assert.fail('Accessed private ' + key); } });
  Object.defineProperty(value.status, 'message', { get() { assert.fail('Accessed private status'); } });
  return value;
};

async function receiver(t, respond = (_, res) => res.writeHead(201, { 'Content-Type': 'application/json' }).end('{}')) {
  const requests = [];
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on('data', value => chunks.push(value));
    req.on('end', () => { requests.push({ body: Buffer.concat(chunks).toString(), headers: req.headers, path: req.url }); respond(req, res, requests); });
  });
  server.listen(0, '127.0.0.1'); await once(server, 'listening');
  t.after(() => new Promise(resolve => { server.close(resolve); server.closeAllConnections(); }));
  const baseUrl = `http://127.0.0.1:${server.address().port}`;
  return { requests, baseUrl, target: options => {
    const target = new FaradaySpanExporter({ baseUrl, capture: capture(), selection, tokenEnv: 'TEST_NODE_CAPTURE_TOKEN', ...options });
    t.after(() => target.shutdown()); return target;
  } };
}

test('native SDK preserves parent links, business result and existing exporters', async t => {
  const r = await receiver(t), target = r.target(), original = trace.getTracerProvider();
  const sink = new InMemorySpanExporter();
  const provider = new TracerProvider({ spanProcessors: [new SimpleSpanProcessor({ exporter: sink }),
    new BatchSpanProcessor({ exporter: target, maxQueueSize: 128, maxExportBatchSize: 16, scheduledDelayMillis: 500 })] });
  t.after(() => provider.shutdown());
  const tracer = provider.getTracer('synthetic.orders');
  const parent = tracer.startSpan('orders.review');
  const child = tracer.startSpan('inventory.read', {}, trace.setSpan(ROOT_CONTEXT, parent));
  const calls = []; calls.push('business-call');
  child.setAttribute('private.note', 'private-attribute-canary'); child.addEvent('exception', { message: 'event-canary' });
  child.setStatus({ code: SpanStatusCode.ERROR, message: 'private-status-canary' }); child.end(); parent.end();
  tracer.startSpan('unselected').end(); provider.getTracer('different.scope').startSpan('orders.review').end();
  await provider.forceFlush({ timeoutMillis: 3000 }); await target.forceFlush();
  assert.deepEqual(calls, ['business-call']); assert.equal(trace.getTracerProvider(), original);
  assert.equal(sink.getFinishedSpans().length, 4); assert.equal(r.requests.length, 2);
  const rows = r.requests.map(r => JSON.parse(r.body));
  const root = rows.find(r => r.operation === 'orders.review'), leaf = rows.find(r => r.operation === 'inventory.read');
  assert.equal(root.context.trace_id, parent.spanContext().traceId);
  assert.equal(root.context.span_id, leaf.context.parent_span_id); assert.equal(leaf.outcome, 'error');
  assert.ok(rows.every(r => r.content === null && r.duration_ms >= 0));
  assert.ok(r.requests.every(r => !r.body.includes('canary') && r.path === '/v1/traces' && r.headers.authorization === 'Bearer ' + TOKEN));
  assert.equal(target.stats().filtered, 2); assert.equal(target.stats().delivered, 2);
});

test('metadata never reads content and retries retain the Python-compatible identity', async t => {
  const r = await receiver(t), target = r.target();
  const value = noContent();
  assert.equal((await exported(target, [value])).code, 0);
  assert.equal((await exported(target, [value])).code, 0);
  assert.equal(r.requests[0].body, r.requests[1].body);
  const body = JSON.parse(r.requests[0].body);
  assert.equal(body.content, null); assert.equal(body.duration_ms, 123);
  assert.match(body.trace_id, /^[a-f0-9-]{14}5/);
});

test('selected strings redact before HTTP; missing attributes omit all content without getters', async t => {
  const r = await receiver(t), target = r.target({ capture: capture(['input', 'output']), selection: textSelection });
  const attributes = { 'approved.input': 'Authorization: Bearer private-canary', 'approved.output': 'Safe reply' };
  Object.defineProperty(attributes, 'private.note', { get() { assert.fail('Enumerated private field'); } });
  assert.equal((await exported(target, [span({ attributes })])).code, 0);
  let body = JSON.parse(r.requests[0].body);
  assert.equal(body.content.input, 'Authorization: [REDACTED]'); assert.equal(body.client_redactions, 1);
  for (const value of [undefined, null, 5, true, ['value'], '', ' '.repeat(20), 'x'.repeat(16001), '\ud800']) {
    assert.equal((await exported(target, [span({ attributes: { 'approved.input': value, 'approved.output': 'Safe' } })])).code, 0);
    assert.equal(JSON.parse(r.requests.at(-1).body).content, null);
  }
  Object.defineProperty(attributes, 'approved.output', { get() { assert.fail('Invoked selected getter'); } });
  assert.equal((await exported(target, [span({ attributes })])).code, 0);
  body = JSON.parse(r.requests.at(-1).body); assert.equal(body.content, null); assert.equal(body.client_redactions, 0);
  assert.equal(target.stats().content_omitted, 10); assert.ok(!JSON.stringify(r.requests).includes('private-canary'));
});

test('common secret formats are removed and metadata secrets are rejected before delivery', async t => {
  const r = await receiver(t), target = r.target({ capture: capture(['input', 'output']), selection: textSelection });
  const secrets = ['fct_' + 'a'.repeat(32) + '.' + 'b'.repeat(43), 'fci_' + 'c'.repeat(32) + '.' + 'd'.repeat(43), '-----BEGIN PRIVATE KEY-----\nsensitive\n-----END PRIVATE KEY-----',
    'Bearer token-canary', 'eyJcanary.signature.secret', 'sk-' + 'x'.repeat(20), 'ghp_' + 'z'.repeat(20), 'AKIA' + 'A'.repeat(16), 'password=canary'];
  for (const secret of secrets) {
    assert.throws(() => r.target({ capture: { ...capture(), source_ref: secret } }), /Invalid capture/);
    assert.equal((await exported(target, [span({ attributes: { 'approved.input': secret, 'approved.output': 'Safe' } })])).code, 0);
    assert.ok(!r.requests.at(-1).body.includes(secret)); assert.ok(JSON.parse(r.requests.at(-1).body).client_redactions > 0);
  }
  assert.throws(() => r.target({ capture: { ...capture(), source_ref: 'Bearer\ncanary' } }), /Invalid capture/);
});

test('configuration requires explicit consent, exact fields and a safe origin', async t => {
  const r = await receiver(t);
  for (const changes of [{ span_names: [] }, { span_names: ['x', 'x'] }, { span_names: ['\ud800'] },
    { instrumentation_scope: 'Bearer canary' }, { input_attribute: 'api_key' }, { input_attribute: 'approved.input' }, { wildcard: true }])
    assert.throws(() => r.target({ selection: { ...selection, ...changes } }), /Invalid capture/);
  const withConsent = capture(['input']); withConsent.consent.policy.project = 'different';
  assert.throws(() => r.target({ capture: withConsent }), /Invalid capture/);
  for (const baseUrl of ['http://example.com', 'http://localhost:8000', 'https://example.com/path', 'https://name:secret@example.com',
    'https://example.com/?token=canary', 'https://example.com/#x', 'https://example.com\n', 'file:///tmp/capture'])
    assert.throws(() => r.target({ baseUrl }));
  assert.throws(() => r.target({ accessClientIdEnv: 'CF_ACCESS_CLIENT_ID' }), /Service access/);
  assert.throws(() => r.target({ exportTimeoutMillis: Infinity }));
  assert.throws(() => r.target({ maxAttempts: 100 }));
  assert.throws(() => r.target({ tokenEnv: 'MISSING_NODE_CAPTURE_TOKEN' }), /credential environment/);
  assert.equal(r.requests.length, 0);
});

test('invalid metadata fails without inventing IDs or times, unsampled spans are filtered', async t => {
  const r = await receiver(t), target = r.target();
  for (const changes of [{ spanContext: () => ({ ...context, spanId: '0'.repeat(16) }) }, { ended: false },
    { endTime: [0, 0] }, { endTime: [18446744074, 0] }, { endTime: [86402, 0] }, { endTime: [1, -1] },
    { status: { code: 3 } }, { parentSpanContext: context },
    { parentSpanContext: { ...context, traceId: '2'.repeat(32), spanId: '3'.repeat(16) } }]) {
    assert.equal((await exported(target, [span(changes)])).code, 1);
    await assert.rejects(target.forceFlush(), /not confirmed/);
  }
  const off = noContent(); off.spanContext = () => ({ ...context, traceFlags: 0 });
  assert.equal((await exported(target, [off, span({ name: 'other' })])).code, 0);
  assert.equal(target.stats().invalid, 9); assert.equal(target.stats().filtered, 2); assert.equal(r.requests.length, 0);
});

test('real SDK sampling does not turn an empty successful flush into a delivered capture', async t => {
  const r = await receiver(t), target = r.target();
  const provider = new TracerProvider({ sampler: new AlwaysOffSampler(), spanProcessors: [new BatchSpanProcessor({ exporter: target })] });
  provider.getTracer(selection.instrumentation_scope).startSpan('orders.review').end();
  await provider.forceFlush(); assert.equal(target.stats().delivered, 0); assert.equal(r.requests.length, 0);
  await provider.shutdown();
});

test('transient failures retry identical sanitized bytes; terminal failures do not retry', async t => {
  const r = await receiver(t, (_, res, rows) => res.writeHead(rows.length < 3 ? 503 : 201, { 'Content-Type': 'application/json', 'Retry-After': '0' }).end('{}'));
  const target = r.target(); assert.equal((await exported(target, [span()])).code, 0);
  assert.equal(r.requests.length, 3); assert.equal(new Set(r.requests.map(r => r.body)).size, 1);
  assert.equal(target.stats().retry_requests, 2);
  const denied = await receiver(t, (_, res) => res.writeHead(403, { 'Content-Type': 'application/json' }).end('{"secret":"never-read"}'));
  const failed = denied.target(); const result = await exported(failed, [span(), span()]);
  assert.equal(result.code, 1); assert.equal(result.error.message, 'Trace delivery was not confirmed');
  assert.equal(denied.requests.length, 1); await assert.rejects(failed.forceFlush());
});

test('Retry-After cannot extend the budget, and redirects or login HTML never acknowledge a capture', async t => {
  const final = await receiver(t);
  for (const [status, headers] of [[429, { 'Retry-After': '60' }], [302, { Location: final.baseUrl + '/capture' }],
    [200, { 'Content-Type': 'text/html' }]]) {
    const r = await receiver(t, (_, res) => res.writeHead(status, headers).end('not-an-acknowledgement'));
    const target = r.target({ exportTimeoutMillis: 100 }); const started = performance.now();
    assert.equal((await exported(target, [span()])).code, 1);
    assert.ok(performance.now() - started < 500); assert.equal(r.requests.length, 1);
  }
  assert.equal(final.requests.length, 0);
});

test('native forceFlush concurrency delivers a full queue within bounded global retention', async t => {
  const r = await receiver(t), target = r.target({ exportTimeoutMillis: 5000 });
  const provider = new TracerProvider({ spanProcessors: [new BatchSpanProcessor({ exporter: target,
    maxQueueSize: 128, maxExportBatchSize: 16, scheduledDelayMillis: 5000, exportTimeoutMillis: 6000 })] });
  t.after(() => provider.shutdown());
  const tracer = provider.getTracer(selection.instrumentation_scope);
  for (let i = 0; i < 128; i++) tracer.startSpan('orders.review').end();
  await provider.forceFlush({ timeoutMillis: 6000 });
  assert.equal(target.stats().delivered, 128); assert.equal(r.requests.length, 128);
  assert.equal(target.stats().rejected_batches, 0); assert.equal(target.stats().retained_bytes, 0);
});

test('global record, byte and batch limits reject before an over-budget batch sends', async t => {
  const r = await receiver(t, () => {}), target = r.target({ exportTimeoutMillis: 1000 });
  const first = exported(target, Array.from({ length: 128 }, () => span()));
  assert.equal(target.stats().retained_records, 128);
  assert.equal((await exported(target, [span()])).code, 1);
  assert.equal((await exported(target, Array(129).fill(span()))).code, 1);
  assert.equal(target.stats().retained_records, 128); await target.shutdown(); assert.equal((await first).code, 1);
  const bytes = r.target({ capture: capture(['input', 'output']), selection: textSelection });
  const large = span({ attributes: { 'approved.input': 'a'.repeat(16000), 'approved.output': 'b'.repeat(16000) } });
  assert.equal((await exported(bytes, Array(35).fill(large))).code, 1); assert.equal(bytes.stats().selected, 0);
  const concurrent = r.target(); const pending = Array.from({ length: 8 }, () => exported(concurrent, [span()]));
  assert.equal(concurrent.stats().active_batches, 8); assert.equal((await exported(concurrent, [span()])).code, 1);
  await concurrent.shutdown(); assert.ok((await Promise.all(pending)).every(r => r.code === 1));
  assert.equal(concurrent.stats().retained_bytes, 0); assert.equal(concurrent.stats().active_batches, 0);
});

test('oversized UTF-8 selected content is omitted as a whole', async t => {
  const r = await receiver(t), target = r.target({ capture: capture(['input', 'output']), selection: textSelection });
  assert.equal((await exported(target, [span({ attributes: { 'approved.input': '界'.repeat(16000), 'approved.output': '界'.repeat(16000) } })])).code, 0);
  assert.equal(JSON.parse(r.requests[0].body).content, null); assert.equal(target.stats().content_omitted, 1);
});

test('hanging responses, forceFlush and shutdown have deadlines; callbacks run once', async t => {
  const r = await receiver(t, () => {}), target = r.target({ exportTimeoutMillis: 100, socketTimeoutMillis: 100 });
  let calls = 0; const started = performance.now();
  const done = new Promise(resolve => target.export([span()], result => { calls++; resolve(result); }));
  await assert.rejects(target.forceFlush({ timeoutMillis: 0 }), /not confirmed/);
  assert.equal((await done).code, 1); assert.ok(performance.now() - started < 800); assert.equal(calls, 1);
  const shutdown = r.target({ exportTimeoutMillis: 10000, socketTimeoutMillis: 10000 });
  const pending = exported(shutdown, [span()]); const now = performance.now();
  await shutdown.shutdown(); assert.equal((await pending).code, 1); assert.ok(performance.now() - now < 500);
  assert.equal((await exported(shutdown, [span()])).code, 1); await assert.rejects(shutdown.forceFlush());
  assert.ok(!JSON.stringify(shutdown.stats()).includes(TOKEN));
});

test('implicit HTTP proxy settings never receive the capture', async t => {
  const proxy = await receiver(t), r = await receiver(t), saved = process.env.HTTP_PROXY;
  process.env.HTTP_PROXY = proxy.baseUrl;
  try { assert.equal((await exported(r.target(), [span()])).code, 0); }
  finally { if (saved === undefined) delete process.env.HTTP_PROXY; else process.env.HTTP_PROXY = saved; }
  assert.equal(r.requests.length, 1); assert.equal(proxy.requests.length, 0);
});
