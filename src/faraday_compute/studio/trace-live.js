"use strict";

let traceReadSequence = 0;
let traceWatch = null;

function newTraceLiveState() {
  return {checkedAt: null, phase: "idle", paused: false, history: false, needsCheck: true, delay: null};
}

function traceLiveState() {
  return state.traceLive ||= newTraceLiveState();
}

function beginTraceRead() {
  return {sequence: ++traceReadSequence, epoch: state.epoch};
}

function currentTraceRead(read) {
  return read.sequence === traceReadSequence && read.epoch === state.epoch && connected();
}

function validateTracePage(page) {
  if (!page || !Array.isArray(page.items) || page.items.length > 100 ||
      !Array.isArray(page.errors) ||
      !(page.next_cursor === null || (Number.isSafeInteger(page.next_cursor) && page.next_cursor > 0)) ||
      !page.items.every(row => row && typeof row.id === "string" && typeof row.project === "string" &&
        typeof row.status === "string" && row.body && typeof row.body === "object" && !Array.isArray(row.body))) {
    throw transportError(true);
  }
}

function applyTraceRead(read, data) {
  if (!currentTraceRead(read)) return false;
  validateTracePage(data.traces);
  if (!Array.isArray(data.traceCredentials?.items) || !data.traceDelivery ||
      typeof data.traceDelivery !== "object" || Array.isArray(data.traceDelivery)) {
    throw transportError(true);
  }
  Object.assign(state, data);
  Object.assign(traceLiveState(), {
    checkedAt: Date.now(), phase: "current", history: false, needsCheck: false, delay: null,
  });
  return true;
}

function renderTraceSnapshot() {
  if (!["traces", "developer"].includes(state.page)) return;
  const field = document.querySelector('#main input[type="search"]');
  const focused = document.activeElement;
  const selection = focused === field && field
    ? [field.selectionStart, field.selectionEnd] : null;
  const action = focused?.closest?.("#main [data-action]");
  const identity = action ? {...action.dataset} : null;
  const position = {top: window.scrollY, left: window.scrollX, behavior: "instant"};
  render();
  if (selection) {
    const next = document.querySelector('#main input[type="search"]');
    next?.focus({preventScroll: true});
    next?.setSelectionRange(...selection);
  } else if (identity) {
    const next = [...document.querySelectorAll("#main [data-action]")].find(
      el => Object.keys(identity).every(key => el.dataset[key] === identity[key]),
    );
    next?.focus({preventScroll: true});
  }
  window.scrollTo(position);
}

function traceLivePresentation() {
  const live = traceLiveState();
  const checked = live.checkedAt
    ? `Last checked ${new Date(live.checkedAt).toLocaleTimeString()}.` : "No inbox check yet.";
  if (live.history) return {title: "Browsing older traces", detail: `${checked} Updates are paused to keep your place.`, action: "Back to latest"};
  if (live.paused) return {title: "Updates paused", detail: `${checked} Resume to check incoming traces.`, action: "Resume updates"};
  if (navigator.onLine === false) return {title: "Offline", detail: `${checked} Updates resume when the connection returns.`, action: "Pause updates", warning: true};
  if (live.phase === "stopped") return {title: "Updates stopped", detail: `${checked} Could not check the inbox. Check your connection or access, then retry.`, action: "Retry updates", warning: true};
  if (document.hidden || document.querySelector("dialog[open]")) return {title: "Updates paused", detail: `${checked} Updates resume when you return to the inbox.`, action: "Pause updates"};
  if (live.phase === "retrying") return {title: "Connection interrupted", detail: `${checked} Showing the last loaded traces. Retrying in ${live.delay / 1000} seconds.`, action: "Pause updates", warning: true};
  return {title: live.phase === "checking" || live.needsCheck ? "Checking for traces…" : "Live updates", detail: `${checked} Checks every 10 seconds while this inbox is open.`, action: "Pause updates"};
}

function traceLivePanel() {
  if (!connected()) return "";
  const view = traceLivePresentation();
  return `<div class="${traceLiveClass(view)}" id="trace-live"><div role="status"><strong id="trace-live-status">${esc(view.title)}</strong><p id="trace-live-detail">${esc(view.detail)}</p></div>${button(view.action, "trace-live-toggle", 'id="trace-live-toggle"', "text-button")}</div>`;
}

function traceLiveClass(view) {
  return "trace-live" + (view.warning ? " trace-live-warning" : view.title === "Live updates" ? " trace-live-current" : "");
}

function updateTraceLiveStatus() {
  const panel = $("#trace-live");
  if (!panel) return;
  const view = traceLivePresentation();
  panel.className = traceLiveClass(view);
  $("#trace-live-status").textContent = view.title;
  $("#trace-live-detail").textContent = view.detail;
  $("#trace-live-toggle").textContent = view.action;
}

function traceWatchAllowed() {
  const live = traceLiveState();
  return connected() && state.workspace && !state.checkingSession && state.page === "traces" &&
    !live.paused && !live.history && live.phase !== "stopped" && !document.hidden &&
    navigator.onLine !== false && !document.querySelector("dialog[open]");
}

function stopTraceWatch() {
  if (traceWatch) clearTimeout(traceWatch.timer);
  traceWatch = null;
}

function currentTraceWatch(view) {
  return traceWatch === view && view.epoch === state.epoch && traceWatchAllowed();
}

function syncTraceWatch() {
  if (!traceWatchAllowed()) {
    stopTraceWatch();
    updateTraceLiveStatus();
    return;
  }
  if (!traceWatch) {
    const view = {epoch: state.epoch, failures: 0};
    traceWatch = view;
    view.timer = setTimeout(() => pollTraceWatch(view), traceLiveState().needsCheck ? 0 : 10000);
  }
  updateTraceLiveStatus();
}

async function pollTraceWatch(view) {
  if (!currentTraceWatch(view)) {
    if (traceWatch === view) syncTraceWatch();
    return;
  }
  traceLiveState().phase = "checking";
  updateTraceLiveStatus();
  let delay = 10000;
  try {
    await refreshTraceData({current: () => currentTraceWatch(view), timeoutMs: 10000});
    if (!currentTraceWatch(view)) return;
    view.failures = 0;
  } catch (error) {
    if (!currentTraceWatch(view)) return;
    if (error.status === 401) {
      disconnect(false);
      state.connectionIssue = "Your token was not accepted. Connect again to reopen the workspace.";
      render();
      return;
    }
    delay = error.retryableRead ? [2000, 5000, 15000, 30000][view.failures++] : undefined;
    Object.assign(traceLiveState(), {phase: delay === undefined ? "stopped" : "retrying", delay});
  } finally {
    if (currentTraceWatch(view)) view.timer = setTimeout(() => pollTraceWatch(view), delay);
    else if (traceWatch === view) stopTraceWatch();
    updateTraceLiveStatus();
  }
}

function traceWatchLifecycle() {
  stopTraceWatch();
  traceLiveState().needsCheck = true;
  syncTraceWatch();
}

function tracePageChanged() {
  stopTraceWatch();
  ++traceReadSequence;
  Object.assign(traceLiveState(), {history: false, needsCheck: true, phase: "idle", delay: null});
}

function toggleTraceWatch() {
  const live = traceLiveState();
  const resume = live.paused || live.history || live.phase === "stopped";
  stopTraceWatch();
  Object.assign(live, {paused: !resume, history: false, needsCheck: true, phase: "idle", delay: null});
  syncTraceWatch();
}

async function loadMoreTraces() {
  const cursor = state.traces.next_cursor;
  if (!cursor) return;
  traceLiveState().history = true;
  stopTraceWatch();
  updateTraceLiveStatus();
  const read = beginTraceRead();
  const next = await api(`/v1/traces?after=${cursor}`);
  if (!currentTraceRead(read) || state.page !== "traces") return;
  validateTracePage(next);
  const items = new Map([...state.traces.items, ...next.items].map(record => [record.id, record]));
  const errors = new Map([...(state.traces.errors || []), ...(next.errors || [])].map(error => [error.id, error]));
  state.traces = {items: [...items.values()], errors: [...errors.values()], next_cursor: next.next_cursor};
  renderTraceSnapshot();
}
