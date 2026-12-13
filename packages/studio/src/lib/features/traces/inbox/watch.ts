import type { Studio } from "#lib/state/studio.svelte.ts";
import { refreshTraceData } from "../data.ts";
import { stopTraceWatch, traceWatchPoll } from "../live.ts";

/** What besides Studio state decides whether the inbox may update. */
export interface TraceWatchView {
    hidden: boolean;
    online: boolean;
    dialog: boolean;
}

export interface TraceLivePresentation {
    title: string;
    detail: string;
    action: string;
    warning?: boolean;
}

/** Milliseconds between inbox checks while nothing fails. */
export const traceWatchInterval = 10000;
/** Retry delays after retryable failures in a row; the next failure stops updates. */
export const traceWatchRetries = [2000, 5000, 15000, 30000];

export const traceTokenRejected =
    "Your token was not accepted. Connect again to reopen the workspace.";

/** Whether a detail view, a form or the connection dialog covers the inbox. */
export function traceDialogOpen(studio: Studio): boolean {
    return Boolean(
        studio.detail ||
        studio.form ||
        studio.openForms > 0 ||
        studio.connectDialogOpen,
    );
}

export function currentTraceWatchView(studio: Studio): TraceWatchView {
    return {
        hidden: typeof document !== "undefined" && document.hidden,
        online: studio.env.online(),
        dialog: traceDialogOpen(studio),
    };
}

export function traceWatchAllowed(
    studio: Studio,
    view: TraceWatchView = currentTraceWatchView(studio),
): boolean {
    const live = studio.traceLive;
    return (
        studio.connected &&
        Boolean(studio.workspace) &&
        !studio.checkingSession &&
        studio.page === "traces" &&
        !live.paused &&
        !live.history &&
        live.phase !== "stopped" &&
        !view.hidden &&
        view.online &&
        !view.dialog
    );
}

export function traceLivePresentation(
    studio: Studio,
    view: TraceWatchView = currentTraceWatchView(studio),
): TraceLivePresentation {
    const live = studio.traceLive;
    const checked = live.checkedAt
        ? `Last checked ${new Date(live.checkedAt).toLocaleTimeString()}.`
        : "No inbox check yet.";
    if (live.history)
        return {
            title: "Browsing older traces",
            detail: `${checked} Updates are paused to keep your place.`,
            action: "Back to latest",
        };
    if (live.paused)
        return {
            title: "Updates paused",
            detail: `${checked} Resume to check incoming traces.`,
            action: "Resume updates",
        };
    if (!view.online)
        return {
            title: "Offline",
            detail: `${checked} Updates resume when the connection returns.`,
            action: "Pause updates",
            warning: true,
        };
    if (live.phase === "stopped")
        return {
            title: "Updates stopped",
            detail: `${checked} Could not check the inbox. Check your connection or access, then retry.`,
            action: "Retry updates",
            warning: true,
        };
    if (view.hidden || view.dialog)
        return {
            title: "Updates paused",
            detail: `${checked} Updates resume when you return to the inbox.`,
            action: "Pause updates",
        };
    if (live.phase === "retrying")
        return {
            title: "Connection interrupted",
            detail: `${checked} Showing the last loaded traces. Retrying in ${(live.delay ?? 0) / 1000} seconds.`,
            action: "Pause updates",
            warning: true,
        };
    return {
        title:
            live.phase === "checking" || live.needsCheck
                ? "Checking for traces…"
                : "Live updates",
        detail: `${checked} Checks every 10 seconds while this inbox is open.`,
        action: "Pause updates",
    };
}

const statusOf = (error: unknown) =>
    (error as { status?: unknown } | null)?.status;

/**
 * Starts the inbox watch when it may run and none is running, or stops it when it may
 * not. The first check runs at once when the inbox needs one.
 */
export function syncTraceWatch(studio: Studio): void {
    if (!traceWatchAllowed(studio)) {
        stopTraceWatch(studio);
        return;
    }
    if (studio.polls.has(traceWatchPoll)) return;
    const epoch = studio.epoch;
    let failures = 0;
    studio.polls.start(traceWatchPoll, {
        scope: "page",
        delay: studio.traceLive.needsCheck ? 0 : traceWatchInterval,
        async run(tick) {
            const current = () =>
                tick.active &&
                epoch === studio.epoch &&
                traceWatchAllowed(studio);
            if (!current()) {
                if (tick.active) {
                    stopTraceWatch(studio);
                    syncTraceWatch(studio);
                }
                return null;
            }
            studio.traceLive.phase = "checking";
            try {
                await refreshTraceData(studio, {
                    current,
                    timeoutMs: traceWatchInterval,
                });
            } catch (error) {
                if (!current()) return null;
                if (statusOf(error) === 401) {
                    studio.disconnect(false);
                    studio.connectionIssue = traceTokenRejected;
                    return null;
                }
                const delay = (error as { retryableRead?: boolean })
                    ?.retryableRead
                    ? traceWatchRetries[failures++]
                    : undefined;
                Object.assign(studio.traceLive, {
                    phase: delay === undefined ? "stopped" : "retrying",
                    delay: delay ?? null,
                });
                return current() && delay !== undefined ? delay : null;
            }
            if (!current()) return null;
            failures = 0;
            return traceWatchInterval;
        },
    });
}

/** Re-checks the inbox after returning to it, such as when a dialog closes or the tab shows. */
export function traceWatchLifecycle(studio: Studio): void {
    stopTraceWatch(studio);
    studio.traceLive.needsCheck = true;
    syncTraceWatch(studio);
}

/** Pauses updates, or resumes them after a pause, browsing history or a stop. */
export function toggleTraceWatch(studio: Studio): void {
    const live = studio.traceLive;
    const resume = live.paused || live.history || live.phase === "stopped";
    stopTraceWatch(studio);
    Object.assign(live, {
        paused: !resume,
        history: false,
        needsCheck: true,
        phase: "idle",
        delay: null,
    });
    syncTraceWatch(studio);
}
