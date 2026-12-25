/**
 * One place that owns every repeating read in Studio, so navigation, closing a detail
 * view and disconnecting can stop them without knowing which features are polling.
 */

/** When a poll stops on its own: closing a detail view, leaving a page, or disconnecting. */
export type PollScope = "detail" | "page" | "connection";

export interface Timers {
    setTimeout(callback: () => void, ms: number): unknown;
    clearTimeout(handle: unknown): void;
}

/** Looks up the global timer functions on every call, so fake timers installed later apply. */
export const globalTimers: Timers = {
    setTimeout: (callback, ms) => setTimeout(callback, ms),
    clearTimeout: (handle) =>
        clearTimeout(handle as ReturnType<typeof setTimeout>),
};

export interface PollTick {
    /** False once the poll was stopped or replaced. A run must then discard its result. */
    readonly active: boolean;
    /** Aborted when the poll stops, so a run can cancel its in-flight request. */
    readonly signal: AbortSignal;
}

export interface PollOptions {
    /** Which events stop this poll. Disconnecting stops every scope. */
    scope: PollScope;
    /** Milliseconds before the first run, or start now under the same cancellation guard. */
    delay: number | "immediate";
    /** One poll step. Returns the delay before the next step, or null to finish. */
    run(tick: PollTick): number | null | Promise<number | null>;
}

export interface PollRegistryOptions {
    timers?: Timers;
    /**
     * Receives an error thrown by a poll step, after that poll stopped. By default the
     * error is rethrown, so it surfaces as an unhandled rejection.
     */
    onError?: (error: unknown, key: string) => void;
}

interface Poll {
    scope: PollScope;
    controller: AbortController;
    timer: unknown;
}

const rethrow = (error: unknown) => {
    throw error;
};

export class PollRegistry {
    readonly #polls = new Map<string, Poll>();
    readonly #timers: Timers;
    readonly #onError: (error: unknown, key: string) => void;

    constructor({
        timers = globalTimers,
        onError = rethrow,
    }: PollRegistryOptions = {}) {
        this.#timers = timers;
        this.#onError = onError;
    }

    /** Starts a poll. A running poll with the same key is stopped first. */
    start(key: string, { scope, delay, run }: PollOptions): void {
        this.stop(key);
        const poll: Poll = {
            scope,
            controller: new AbortController(),
            timer: undefined,
        };
        this.#polls.set(key, poll);
        const tick: PollTick = {
            get active() {
                return !poll.controller.signal.aborted;
            },
            signal: poll.controller.signal,
        };
        const step = async () => {
            poll.timer = undefined;
            let next: number | null;
            try {
                next = await run(tick);
            } catch (error) {
                // A failing step must not keep polling, and the error must not vanish.
                if (tick.active) this.stop(key);
                this.#onError(error, key);
                return;
            }
            if (!tick.active) return;
            if (next === null) this.stop(key);
            else poll.timer = this.#timers.setTimeout(step, next);
        };
        if (delay === "immediate") void step();
        else poll.timer = this.#timers.setTimeout(step, delay);
    }

    stop(key: string): void {
        const poll = this.#polls.get(key);
        if (!poll) return;
        this.#polls.delete(key);
        this.#timers.clearTimeout(poll.timer);
        poll.controller.abort();
    }

    /** Stops every poll in the given scopes, such as `"detail"` when a detail view closes. */
    stopScope(...scopes: PollScope[]): void {
        for (const [key, poll] of [...this.#polls])
            if (scopes.includes(poll.scope)) this.stop(key);
    }

    stopAll(): void {
        for (const key of [...this.#polls.keys()]) this.stop(key);
    }

    has(key: string): boolean {
        return this.#polls.has(key);
    }
}
