import { performance } from 'node:perf_hooks';
import { captureSpan, configuration } from './contract.js';
import { delay, DeliveryError, httpTransport } from './transport.js';

export { checkTraceConnection } from './connection.js';

const MAX_BATCHES = 8, MAX_SPANS = 128, MAX_BYTES = 1_048_576;
const failure = () => new Error('Trace delivery was not confirmed');

/** Native Node.js OpenTelemetry exporter. Use the application's BatchSpanProcessor. */
export class FaradaySpanExporter {
  #policy; #selection; #send; #timeout; #socketTimeout; #attempts;
  #stop = new AbortController(); #active = new Set(); #lastSuccess = true;
  #records = 0; #bytes = 0;
  #counts = { seen: 0, filtered: 0, invalid: 0, selected: 0, content_omitted: 0,
    delivered: 0, delivery_failed: 0, retry_requests: 0, timed_out: 0, rejected_batches: 0 };

  constructor({ baseUrl, capture, selection, tokenEnv = 'FARADAY_TRACE_TOKEN',
    exportTimeoutMillis = 2000, socketTimeoutMillis = 2000, maxAttempts = 3,
    accessClientIdEnv, accessClientSecretEnv } = {}) {
    const configured = configuration(capture, selection);
    this.#policy = configured.policy; this.#selection = configured.selection;
    for (const timeout of [exportTimeoutMillis, socketTimeoutMillis])
      if (!Number.isSafeInteger(timeout) || timeout < 100 || timeout > 10000)
        throw new TypeError('Choose a timeout between 100 and 10000 milliseconds');
    if (!Number.isSafeInteger(maxAttempts) || maxAttempts < 1 || maxAttempts > 5)
      throw new TypeError('Choose between one and five attempts');
    this.#timeout = exportTimeoutMillis; this.#socketTimeout = socketTimeoutMillis; this.#attempts = maxAttempts;
    this.#send = httpTransport(baseUrl, tokenEnv, accessClientIdEnv, accessClientSecretEnv);
  }

  #count = (name, amount = 1) => { this.#counts[name] += amount; };
  stats() { return { ...this.#counts, active_batches: this.#active.size,
    retained_records: this.#records, retained_bytes: this.#bytes, closed: this.#stop.signal.aborted }; }

  #report(callback, success) {
    try { callback(success ? { code: 0 } : { code: 1, error: failure() }); } catch { /* Do not log caller exceptions. */ }
  }

  export(spans, resultCallback) {
    if (typeof resultCallback !== 'function') throw new TypeError('Provide an export result callback');
    const reject = () => { this.#lastSuccess = false; this.#count('rejected_batches'); queueMicrotask(() => this.#report(resultCallback, false)); };
    if (this.#stop.signal.aborted || this.#active.size >= MAX_BATCHES || !Array.isArray(spans) || spans.length > MAX_SPANS) return reject();
    const deadline = performance.now() + this.#timeout;
    this.#count('seen', spans.length);
    const payloads = []; let size = 0, valid = true;
    for (const span of spans) {
      if (performance.now() >= deadline) { this.#count('timed_out'); return reject(); }
      try {
        const payload = captureSpan(span, this.#policy, this.#selection, this.#count);
        if (!payload) { this.#count('filtered'); continue; }
        payloads.push(payload); size += payload.length;
        if (size + this.#bytes > MAX_BYTES || payloads.length + this.#records > MAX_SPANS) return reject();
      } catch { this.#count('invalid'); valid = false; }
    }
    this.#count('selected', payloads.length); this.#bytes += size; this.#records += payloads.length;
    // Native JS processors can export several batches concurrently during forceFlush.
    // Reserve a global byte/record limit; no unbounded promise chain or second span queue.
    const task = Promise.resolve().then(async () => {
      for (const payload of payloads) if (!await this.#deliver(payload, deadline)) return false;
      return valid;
    }).catch(() => false).then(success => {
      this.#lastSuccess = success; this.#bytes -= size; this.#records -= payloads.length;
      this.#active.delete(task); this.#report(resultCallback, success); return success;
    });
    this.#active.add(task);
  }

  async #deliver(payload, deadline) {
    const signal = this.#stop.signal;
    for (let attempt = 0; attempt < this.#attempts; attempt++) {
      const remaining = deadline - performance.now();
      if (signal.aborted || remaining <= 0) { this.#count('timed_out'); break; }
      if (attempt) this.#count('retry_requests');
      try {
        await this.#send(payload, signal, Math.max(1, Math.min(this.#socketTimeout, remaining)));
        this.#count('delivered'); return true;
      } catch (error) {
        if (error instanceof DeliveryError && error.timedOut) this.#count('timed_out');
        if (!(error instanceof DeliveryError) || !error.retryable || attempt + 1 === this.#attempts || signal.aborted) break;
        const wait = error.retryAfter ?? 50 * 2 ** attempt;
        if (wait >= deadline - performance.now()) { this.#count('timed_out'); break; }
        await delay(wait, signal);
      }
    }
    this.#count('delivery_failed'); return false;
  }

  async forceFlush({ timeoutMillis = 30000 } = {}) {
    if (!Number.isSafeInteger(timeoutMillis) || timeoutMillis < 0 || timeoutMillis > 30000) throw failure();
    let timer;
    try {
      const results = await Promise.race([
        Promise.all([...this.#active]),
        new Promise((_, reject) => { timer = setTimeout(() => reject(failure()), timeoutMillis); }),
      ]);
      if (this.#stop.signal.aborted || results.some(success => !success) || !this.#lastSuccess) throw failure();
    } finally { clearTimeout(timer); }
  }

  async shutdown() {
    this.#stop.abort();
    await Promise.all([...this.#active]);
  }
}
