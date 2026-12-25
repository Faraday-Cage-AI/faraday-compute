import {
    nextReadDelay,
    retryAfterMs,
    transportError,
} from "#lib/api/errors.ts";
import { requestSession, type FetchFunction } from "#lib/api/fetch.ts";
import type { Timers } from "#lib/polling/registry.ts";
import {
    lastSignInHandoff,
    recordSignInHandoff,
    rememberWorkspace,
} from "#lib/storage.ts";
import { isCompanySession, type CompanySession } from "./types.ts";

/** The Studio state the company session reads and writes. */
export interface SessionHost {
    readonly workspaceId?: string;
    readonly invitation?: string;
    session: CompanySession | null;
    checkingSession: boolean;
    reopeningSession: boolean;
    sessionIssue: string;
    connectionIssue: string;
    readonly epoch: number;
    readonly writes: number;
    readonly openForms: number;
    readonly inference: { readonly pending: boolean };
    refresh(): Promise<void>;
    disconnect(announce: boolean): void;
}

export interface SessionEnvironment {
    fetch: FetchFunction;
    reload(): void;
    /** Opens `url` in place of the current page, leaving no history entry. */
    replace(url: string): void;
    online(): boolean;
    timers: Timers;
}

interface ConnectionView {
    epoch: number;
    failures: number;
    waitedMs: number;
    timer?: unknown;
}

// Server tests cannot load $app/paths, so this repeats `resolve("/chat")` for the
// `/studio` base set in vite.config.ts.
export const memberChatPath = "/studio/chat";

const retryDelays = [2000, 5000, 15000, 30000];
const handoffInterval = 60000;
// The largest delay setTimeout accepts; a longer one fires immediately.
const maxTimerDelay = 2147483647;

/**
 * Opens the workspace from the company cookie session, retrying unavailable reads a
 * bounded number of times, and ends the session when it expires or is refused.
 */
export class CompanySessionMachine {
    readonly #host: SessionHost;
    readonly #env: SessionEnvironment;
    #view: ConnectionView | null = null;
    #sessionTimer: unknown;
    #renewTimer: unknown;

    constructor(host: SessionHost, env: SessionEnvironment) {
        this.#host = host;
        this.#env = env;
    }

    canReopen(): boolean {
        const host = this.#host;
        // Never navigate away from a write, stream, or open form. No request is replayed.
        if (
            !host.session ||
            host.writes > 0 ||
            host.inference.pending ||
            host.openForms > 0
        )
            return false;
        if (!this.#env.online()) return false;
        try {
            const previous = lastSignInHandoff();
            const now = Date.now();
            if (previous && now - previous < handoffInterval) return false;
            // Only a timestamp is persisted. Keep the page in the URL, never private data.
            recordSignInHandoff(now);
            return true;
        } catch {
            // Storage can be disabled. A manual sign-in is safer than a redirect loop.
            return false;
        }
    }

    /** Cancels a pending check or retry. */
    stop(): void {
        if (this.#view) this.#env.timers.clearTimeout(this.#view.timer);
        this.#view = null;
        this.#host.checkingSession = false;
    }

    clearSessionTimer(): void {
        this.#env.timers.clearTimeout(this.#sessionTimer);
        this.#sessionTimer = undefined;
        this.#env.timers.clearTimeout(this.#renewTimer);
        this.#renewTimer = undefined;
    }

    expire(message?: string, recover = false): void {
        const host = this.#host;
        const reopening = recover && !message && this.canReopen();
        const pending = host.writes > 0 || host.inference.pending;
        host.disconnect(false);
        host.reopeningSession = reopening;
        host.sessionIssue =
            message ||
            (pending
                ? "Your session ended during a request. Sign in, then check its saved status before trying again."
                : "Your company session ended. Sign in to return to your saved work.");
        if (reopening) this.#env.reload();
    }

    #current(view: ConnectionView): boolean {
        return this.#view === view && view.epoch === this.#host.epoch;
    }

    async connect(view?: ConnectionView): Promise<void> {
        const host = this.#host;
        if (!view) {
            this.stop();
            view = { epoch: host.epoch, failures: 0, waitedMs: 0 };
            this.#view = view;
            host.sessionIssue = "";
            host.connectionIssue = "";
        }
        if (!this.#current(view)) return;
        host.checkingSession = true;
        try {
            let response: Response;
            try {
                response = await requestSession(
                    this.#env.fetch,
                    host.workspaceId,
                    !!host.invitation,
                );
            } catch {
                throw transportError(true);
            }
            if (!this.#current(view)) return;
            if (response.status === 401) {
                if (
                    host.session ||
                    response.headers.get("X-Faraday-Authentication") ===
                        "company"
                ) {
                    this.expire(undefined, true);
                } else {
                    // A local token-only instance has no cookie session to restore.
                    host.connectionIssue = "";
                    this.stop();
                }
                return;
            }
            if (response.status === 403) {
                rememberWorkspace("home");
                this.expire(
                    "Your company identity cannot open this workspace. Check access, then sign in again.",
                );
                return;
            }
            if (!response.ok) {
                const error = transportError(true);
                error.retryAfterMs = retryAfterMs(response);
                error.retryableRead =
                    response.status >= 500 && response.status <= 599;
                throw error;
            }
            let session: unknown;
            try {
                session = await response.json();
            } catch {
                throw transportError(true);
            }
            if (!this.#current(view)) return;
            if (!isCompanySession(session))
                throw new Error("Unexpected session response");
            const previous = host.session;
            const wrongWorkspace =
                host.workspaceId &&
                host.workspaceId !== "home" &&
                session.tenant !== host.workspaceId;
            if (
                wrongWorkspace ||
                (previous &&
                    (["method", "email", "tenant", "role"] as const).some(
                        (key) => previous[key] !== session[key],
                    ))
            ) {
                this.expire(
                    "Your signed-in account or workspace changed. Reopen Studio to load the new workspace.",
                );
                return;
            }
            const remaining = session.expires_at * 1000 - Date.now();
            if (remaining <= 0) {
                this.expire(undefined, true);
                return;
            }
            if (session.role === "member") {
                // Members only have chat access. Leave before any workspace read.
                this.stop();
                this.#env.replace(memberChatPath);
                return;
            }
            host.session = session;
            this.clearSessionTimer();
            this.#sessionTimer = this.#env.timers.setTimeout(
                () => this.expire(undefined, true),
                Math.min(remaining, maxTimerDelay),
            );
            // Failed refresh attempts must not cancel the hard expiry timer.
            if (session.method === "cognito" && remaining > 300000) {
                this.#renewTimer = this.#env.timers.setTimeout(
                    () => this.connect(),
                    Math.min(remaining - 240000, maxTimerDelay),
                );
            }
            host.connectionIssue = "";
            if (session.role !== "chooser") await host.refresh();
            if (!this.#current(view)) return;
            this.stop();
        } catch (error) {
            if (!this.#current(view)) return;
            const delay = nextReadDelay(
                error,
                retryDelays[view.failures++],
                view.waitedMs,
            );
            if (delay !== undefined) {
                view.waitedMs += delay;
                host.connectionIssue = `Workspace temporarily unavailable. Checking again in ${delay / 1000} seconds.`;
                const retry = view;
                view.timer = this.#env.timers.setTimeout(
                    () => this.connect(retry),
                    delay,
                );
            } else {
                this.stop();
                host.connectionIssue =
                    "Could not open your workspace. Retry the connection, or reload the page to check company sign-in.";
            }
        }
    }
}
