import { createHash } from 'node:crypto';

export const MAX_BYTES = 65_536;
const NAME = /^[a-z][a-z0-9-]{0,62}$/;
const SECRET_KEY = /password|passwd|secret|token|authorization|cookie|credential|api.?key/i;
const SECRET_PATTERNS = [
  /\bfc[ti]_[a-f0-9]{32}\.[A-Za-z0-9_-]{43}\b/g,
  /-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----/g,
  /\bBearer\s+[A-Za-z0-9._~+/=-]+/gi,
  /\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/g,
  /\b(?:sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{12,}|AKIA[A-Z0-9]{16})\b/g,
  /(?:password|passwd|api[_-]?key|secret|access[_-]?token)["']?\s*[=:]\s*["']?[^\s,;}]+/gi,
];

function invalid() { throw new TypeError('Invalid capture policy or span selection'); }

function object(value, keys) {
  if (!value || ![Object.prototype, null].includes(Object.getPrototypeOf(value))) invalid();
  const descriptors = Object.getOwnPropertyDescriptors(value);
  if (Object.keys(descriptors).some(key => !keys.includes(key) || !('value' in descriptors[key]))) invalid();
  return value;
}

function text(value, max) {
  if (typeof value !== 'string' || value.length > max * 2 || !value.isWellFormed()) invalid();
  value = value.trim();
  if (!value || [...value].length > max) invalid();
  return value;
}

function name(value) {
  value = text(value, 63);
  if (!NAME.test(value)) invalid();
  return value;
}

function choice(value, allowed) { if (!allowed.includes(value)) invalid(); return value; }
function integer(value, min, max) {
  if (!Number.isSafeInteger(value) || value < min || value > max) invalid();
  return value;
}

function list(value, max, validate) {
  if (!Array.isArray(value) || !value.length || value.length > max) invalid();
  const result = value.map(validate);
  if (new Set(result).size !== result.length) invalid();
  return result;
}

export function redactText(value) {
  let count = 0;
  for (const pattern of SECRET_PATTERNS) value = value.replace(pattern, () => { count++; return '[REDACTED]'; });
  return { value, count };
}

function hasSecret(value) {
  if (typeof value === 'string') return redactText(value).count > 0;
  if (value && typeof value === 'object') return Object.values(value).some(hasSecret);
  return false;
}

function reference(value) {
  value = text(value, 160);
  if (/[\u0000-\u001f]/.test(value) || redactText(value).count) invalid();
  return value;
}

function unicodeOrder(a, b) {
  const left = [...a], right = [...b];
  for (let i = 0; i < Math.min(left.length, right.length); i++) {
    const difference = left[i].codePointAt(0) - right[i].codePointAt(0);
    if (difference) return difference;
  }
  return left.length - right.length;
}

function sourcePolicy(raw) {
  object(raw, ['tenant', 'project', 'principals', 'allowed_uses', 'rights_ref', 'approved_by']);
  return {
    tenant: name(raw.tenant), project: name(raw.project),
    principals: list(raw.principals, 100, value => { value = text(value, 160); if (value === '*') invalid(); return value; }).sort(unicodeOrder),
    allowed_uses: list(raw.allowed_uses, 3, value => choice(value, ['reference', 'training', 'evaluation'])).sort(),
    rights_ref: text(raw.rights_ref, 1000), approved_by: text(raw.approved_by, 160),
  };
}

export function capturePolicy(capture) {
  object(capture, ['project', 'workflow', 'evidence_kind', 'source_kind', 'source_ref', 'code_revision', 'model', 'release', 'consent']);
  const policy = {
    project: name(capture.project), workflow: name(capture.workflow),
    evidence_kind: choice(capture.evidence_kind, ['synthetic', 'customer']),
    source_kind: choice(capture.source_kind ?? 'application', ['application', 'erp', 'code', 'inference']),
    source_ref: text(capture.source_ref, 1000),
    code_revision: capture.code_revision == null ? null : text(capture.code_revision, 160),
    model: capture.model == null ? null : text(capture.model, 200),
    release: capture.release == null ? null : name(capture.release), consent: null,
  };
  if (capture.consent != null) {
    const c = object(capture.consent, ['policy', 'fields', 'retention_days', 'redaction_ref']);
    policy.consent = {
      policy: sourcePolicy(c.policy),
      fields: list(c.fields, 4, value => choice(value, ['input', 'output', 'calls', 'outcomes'])).sort(),
      retention_days: integer(c.retention_days, 1, 30), redaction_ref: text(c.redaction_ref, 1000),
    };
    if (policy.consent.policy.project !== policy.project) invalid();
  }
  // Only the known, bounded policy tree can reach serialization. No raw application objects.
  const policyText = JSON.stringify(policy);
  if (Buffer.byteLength(policyText) > MAX_BYTES || hasSecret(policy)) invalid();
  return policy;
}

export function policyDigest(policy) {
  const ordered = value => Array.isArray(value) ? value.map(ordered) :
    value && typeof value === 'object' ? Object.fromEntries(
      Object.keys(value).sort(unicodeOrder).map(key => [key, ordered(value[key])])) : value;
  return createHash('sha256').update(JSON.stringify(ordered(policy))).digest('hex');
}

export function configuration(capture, selection) {
  const policy = capturePolicy(capture);
  object(selection, ['instrumentation_scope', 'span_names', 'input_attribute', 'output_attribute']);
  const select = {
    instrumentation_scope: reference(selection.instrumentation_scope),
    span_names: list(selection.span_names, 32, reference),
  };
  for (const field of ['input', 'output']) {
    const key = field + '_attribute';
    if (selection[key] != null) {
      select[key] = reference(selection[key]);
      if (SECRET_KEY.test(select[key]) || !policy.consent?.fields.includes(field)) invalid();
    }
  }
  return { policy, selection: select };
}

function spanContext(value) {
  if (!value || typeof value.traceId !== 'string' || typeof value.spanId !== 'string' ||
      !/^[a-f0-9]{32}$/.test(value.traceId) || /^0+$/.test(value.traceId) ||
      !/^[a-f0-9]{16}$/.test(value.spanId) || /^0+$/.test(value.spanId)) invalid();
  integer(value.traceFlags, 0, 255);
  return value;
}

function nanoseconds(value) {
  if (!Array.isArray(value) || value.length !== 2) invalid();
  integer(value[0], 0, 18_446_744_073); integer(value[1], 0, 999_999_999);
  const n = BigInt(value[0]) * 1_000_000_000n + BigInt(value[1]);
  if (n <= 0 || n >= 2n ** 64n) invalid();
  return n;
}

function captureId(project, traceId, spanId) {
  // UUID v5, URL namespace: the same identity as the Python exporter.
  const namespace = Buffer.from('6ba7b8119dad11d180b400c04fd430c8', 'hex');
  const value = createHash('sha1').update(namespace).update(`faraday-compute:otel:${project}:${traceId}:${spanId}`).digest().subarray(0, 16);
  value[6] = (value[6] & 15) | 80; value[8] = (value[8] & 63) | 128;
  const hex = value.toString('hex');
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

export function captureSpan(span, policy, selection, count) {
  if (!span || typeof span !== 'object') invalid();
  if (!selection.span_names.includes(span.name) || span.instrumentationScope?.name !== selection.instrumentation_scope) return null;
  const context = spanContext(span.spanContext());
  if (!(context.traceFlags & 1)) return null;
  const parent = span.parentSpanContext == null ? null : spanContext(span.parentSpanContext);
  if (parent && (parent.traceId !== context.traceId || parent.spanId === context.spanId)) invalid();
  if (span.ended !== true) invalid();
  const duration = nanoseconds(span.endTime) - nanoseconds(span.startTime);
  if (duration < 0n || duration > 86_400_000_000_000n) invalid();
  const status = choice(span.status.code, [0, 1, 2]);
  const body = {
    ...policy, trace_id: captureId(policy.project, context.traceId, context.spanId),
    request_id: null, outcome: status === 2 ? 'error' : 'completed',
    duration_ms: Number(duration / 1_000_000n), input_tokens: null, output_tokens: null,
    client_redactions: 0, content: null,
    context: { trace_id: context.traceId, span_id: context.spanId, parent_span_id: parent?.spanId ?? null, sampled: true },
    operation: span.name,
  };
  const fields = ['input', 'output'].filter(field => selection[field + '_attribute']);
  if (fields.length) {
    try {
      const attributes = span.attributes;
      const content = { input: null, output: null, calls: null };
      let redactions = 0;
      for (const field of fields) {
        // Read only the named own value; never enumerate attributes or invoke their getters.
        const descriptor = attributes && Object.getOwnPropertyDescriptor(attributes, selection[field + '_attribute']);
        if (!descriptor || !('value' in descriptor)) invalid();
        const sanitized = redactText(text(descriptor.value, 16000));
        content[field] = sanitized.value; redactions += sanitized.count;
      }
      body.content = content; body.client_redactions = redactions;
      if (Buffer.byteLength(JSON.stringify(body)) > MAX_BYTES) invalid();
    } catch {
      body.content = null; body.client_redactions = 0; count('content_omitted');
    }
  }
  // In metadata mode no attributes, events, resource data or exception descriptions were accessed.
  const payload = Buffer.from(JSON.stringify(body));
  if (payload.length > MAX_BYTES) invalid();
  return payload;
}
