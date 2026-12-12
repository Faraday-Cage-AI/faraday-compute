"use strict";

let companyConnection = null;
let activeStudioWrites = 0;

function workspaceGate() {
  const opening = state.checkingSession || state.reopeningSession;
  const title = state.reopeningSession ? "Reconnecting your workspace" : opening
    ? "Opening your workspace" : state.sessionIssue ? "Sign in to continue"
      : state.connectionIssue ? "Workspace unavailable" : "Open your workspace";
  const description = state.reopeningSession ? "Checking your company sign-in. Your saved work stays here."
    : state.connectionIssue || (opening ? "Loading your saved data and runs."
      : state.sessionIssue || "Connect to this instance to load your data, training runs and models.");
  const actions = opening ? '<span class="session-loader" aria-hidden="true"></span>'
    : state.sessionIssue ? button("Continue with company sign-in", "connection-reload", "", "primary")
      : state.connectionIssue ? button("Retry connection", "connection-retry", "", "primary") + button("Check company sign-in", "connection-reload")
        : button("Connect to instance", "connect", "", "primary");
  return `<section class="workspace-gate" aria-labelledby="workspace-gate-title" aria-busy="${Boolean(opening)}"><span class="workspace-gate-icon">${icon("models")}</span><h2 id="workspace-gate-title">${title}</h2><p role="status">${esc(description)}</p><div class="button-row">${actions}</div></section>`;
}

function canReopenCompanySession() {
  // Never navigate away from a write, stream, or open form. No request is replayed.
  if (!state.session || activeStudioWrites || state.inference.pending ||
      document.querySelector("dialog[open] form")) return false;
  if (typeof navigator !== "undefined" && navigator.onLine === false) return false;
  try {
    const key = "faraday.studio.signin-at";
    const previous = Number(sessionStorage.getItem(key));
    const now = Date.now();
    if (previous && now - previous < 60000) return false;
    // Only a timestamp is persisted. Keep the page in the URL, never private data.
    sessionStorage.setItem(key, String(now));
    return true;
  } catch {
    // Storage can be disabled. A manual sign-in is safer than a redirect loop.
    return false;
  }
}

function transportError(read) {
  const error = new Error(read
    ? "Could not reach this instance. Check the connection and try again."
    : "The request did not finish. Its outcome is unknown; refresh and inspect the record before retrying.");
  error.retryableRead = read;
  return error;
}

function stopCompanyConnection() {
  if (companyConnection) clearTimeout(companyConnection.timer);
  companyConnection = null;
  state.checkingSession = false;
}

function companyConnectionCurrent(view) {
  return companyConnection === view && view.epoch === state.epoch;
}

function expireSession(message, recover = false) {
  const reopening = recover && !message && canReopenCompanySession();
  const pending = activeStudioWrites || state.inference.pending;
  disconnect(false);
  state.reopeningSession = reopening;
  state.sessionIssue = message || (pending
    ? "Your session ended during a request. Sign in, then check its saved status before trying again."
    : "Your company session ended. Sign in to return to your saved work.");
  render();
  if (reopening) location.reload();
}

async function connectCompanySession(view) {
  if (!view) {
    stopCompanyConnection();
    view = {epoch: state.epoch, failures: 0};
    companyConnection = view;
    state.sessionIssue = "";
    state.connectionIssue = "";
  }
  if (!companyConnectionCurrent(view)) return;
  state.checkingSession = true;
  render();
  try {
    let response;
    try {
      response = await fetch("/v1/session", {
        headers: {"X-Requested-With": "XMLHttpRequest"},
        credentials: "same-origin",
        cache: "no-store",
        redirect: "error",
        signal: AbortSignal.timeout(15000),
      });
    } catch {
      throw transportError(true);
    }
    if (!companyConnectionCurrent(view)) return;
    if (response.status === 401) {
      if (state.session || response.headers.get("X-Faraday-Authentication") === "company") {
        expireSession(undefined, true);
      } else {
        // A local token-only instance has no cookie session to restore.
        state.connectionIssue = "";
        stopCompanyConnection();
        render();
      }
      return;
    }
    if (response.status === 403) {
      expireSession("Your company identity cannot open this workspace. Check access, then sign in again.");
      return;
    }
    if (!response.ok) {
      const error = transportError(true);
      error.retryableRead = response.status >= 500 && response.status <= 599;
      throw error;
    }
    let session;
    try {
      session = await response.json();
    } catch {
      throw transportError(true);
    }
    if (!companyConnectionCurrent(view)) return;
    if (session.method !== "cloudflare_access" || typeof session.email !== "string" ||
        typeof session.tenant !== "string" || !["operator", "member"].includes(session.role) ||
        !Number.isSafeInteger(session.expires_at)) {
      throw new Error("Unexpected session response");
    }
    if (state.session && ["method", "email", "tenant", "role"].some(
      key => state.session[key] !== session[key],
    )) {
      expireSession("Your signed-in account or workspace changed. Reopen Studio to load the new workspace.");
      return;
    }
    const remaining = session.expires_at * 1000 - Date.now();
    if (remaining <= 0) {
      expireSession(undefined, true);
      return;
    }
    if (session.role === "member") {
      stopCompanyConnection();
      location.replace("/studio/chat.html");
      return;
    }
    state.session = session;
    clearTimeout(sessionTimer);
    sessionTimer = setTimeout(() => expireSession(undefined, true), Math.min(remaining, 2147483647));
    state.connectionIssue = "";
    await refresh();
    if (!companyConnectionCurrent(view)) return;
    stopCompanyConnection();
    render();
  } catch (error) {
    if (!companyConnectionCurrent(view)) return;
    const delay = [2000, 5000, 15000, 30000][view.failures++];
    if (error.retryableRead && delay !== undefined) {
      state.connectionIssue = `Workspace temporarily unavailable. Checking again in ${delay / 1000} seconds. No work was submitted.`;
      view.timer = setTimeout(() => connectCompanySession(view), delay);
    } else {
      stopCompanyConnection();
      state.connectionIssue = "Could not open your workspace. Retry the connection, or reload the page to check company sign-in. No work was submitted.";
    }
    render();
  }
}
