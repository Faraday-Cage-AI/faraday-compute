"use strict";

let companyConnection = null;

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

function expireSession(message) {
  disconnect(false);
  state.sessionIssue = message ||
    "Your company session ended. Sign in again to reopen your workspace.";
  render();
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
        expireSession();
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
        typeof session.tenant !== "string" || session.role !== "operator" ||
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
      expireSession();
      return;
    }
    state.session = session;
    clearTimeout(sessionTimer);
    sessionTimer = setTimeout(expireSession, Math.min(remaining, 2147483647));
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
