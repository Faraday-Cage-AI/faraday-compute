import http from 'node:http';
import https from 'node:https';

export class DeliveryError extends Error {
  constructor(retryable = false, retryAfter = null, timedOut = false) {
    super('Trace delivery failed'); this.retryable = retryable;
    this.retryAfter = retryAfter; this.timedOut = timedOut;
  }
}

function credential(name, minimum = 1) {
  if (typeof name !== 'string' || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name))
    throw new TypeError('Configure the selected credential environment variable');
  const value = process.env[name] ?? '';
  if (value.length < minimum || value.length > 4096 || /[^\x21-\x7e]/.test(value))
    throw new TypeError('Configure the selected credential environment variable');
  return value;
}

export function requestConfiguration(baseUrl, tokenEnv, accessClientIdEnv, accessClientSecretEnv) {
  if (typeof baseUrl !== 'string') throw new TypeError('Choose an approved operator origin');
  let origin;
  try { origin = new URL(baseUrl); } catch { throw new TypeError('Choose an approved operator origin'); }
  if (/[\u0000-\u0020]/.test(baseUrl) ||
      !['http:', 'https:'].includes(origin.protocol) || origin.username || origin.password ||
      origin.search || origin.hash || origin.pathname !== '/' ||
      (origin.protocol === 'http:' && !['127.0.0.1', '[::1]'].includes(origin.hostname)))
    throw new TypeError('Use an HTTPS operator origin or an HTTP loopback IP');
  const headers = { 'Content-Type': 'application/json', Authorization: 'Bearer ' + credential(tokenEnv, 32) };
  if (accessClientIdEnv || accessClientSecretEnv) {
    if (!accessClientIdEnv || !accessClientSecretEnv || origin.protocol !== 'https:')
      throw new TypeError('Service access requires HTTPS and both environment names');
    headers['CF-Access-Client-Id'] = credential(accessClientIdEnv);
    headers['CF-Access-Client-Secret'] = credential(accessClientSecretEnv);
  }
  return { origin, headers };
}

export function httpTransport(baseUrl, tokenEnv, accessClientIdEnv, accessClientSecretEnv) {
  const { origin, headers } = requestConfiguration(baseUrl, tokenEnv, accessClientIdEnv, accessClientSecretEnv);
  const target = new URL('/v1/traces', origin);
  const send = origin.protocol === 'https:' ? https.request : http.request;
  return (payload, signal, timeoutMillis) => new Promise((resolve, reject) => {
    let timer, request, settled = false;
    const finish = error => {
      if (settled) return;
      settled = true; clearTimeout(timer); signal.removeEventListener('abort', cancel);
      if (error) reject(error); else resolve();
    };
    const cancel = () => { request?.destroy(); finish(new DeliveryError()); };
    if (signal.aborted) return cancel();
    // A private agent bypasses global proxy configuration. TLS verification stays explicit.
    request = send(target, { method: 'POST', headers: { ...headers, 'Content-Length': payload.length }, agent: false, rejectUnauthorized: true }, response => {
      const status = response.statusCode;
      const rawDelay = response.headers['retry-after'];
      const delay = typeof rawDelay === 'string' && /^\d{1,10}$/.test(rawDelay) ? Math.min(Number(rawDelay), 3600) * 1000 : null;
      const json = /^application\/json(?:;|$)/i.test(response.headers['content-type'] ?? '');
      response.destroy(); // Acknowledge headers only; never read or retain returned capture content.
      if ((status === 200 || status === 201) && json) finish();
      else finish(new DeliveryError(status === 429 || status >= 500 && status <= 599, delay));
    });
    request.on('error', () => finish(new DeliveryError(true)));
    signal.addEventListener('abort', cancel, { once: true });
    timer = setTimeout(() => { request.destroy(); finish(new DeliveryError(true, null, true)); }, timeoutMillis);
    request.end(payload);
  });
}

export function delay(milliseconds, signal) {
  return new Promise(resolve => {
    const done = () => { clearTimeout(timer); signal.removeEventListener('abort', done); resolve(); };
    const timer = setTimeout(done, milliseconds);
    signal.addEventListener('abort', done, { once: true });
    if (signal.aborted) done();
  });
}
