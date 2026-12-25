import { isRetryableRead, nextReadDelay } from "#lib/api/errors.ts";

const delays = [3000, 5000, 15000, 30000] as const;

export const managedUpdatesInterrupted =
    "Updates interrupted. Retrying in 3 seconds.";
export const managedUpdatesPaused = "Updates paused. Refresh to try again.";

/**
 * The list and catalog are one snapshot. A quick failure must not hide a
 * longer Retry-After (or a permanent failure) from the other request.
 */
export async function pairedRead<A, B>(
    catalog: Promise<A>,
    runs: Promise<B>,
): Promise<[A, B]> {
    const [left, right] = await Promise.allSettled([catalog, runs]);
    if (left.status === "fulfilled") {
        if (right.status === "rejected") throw right.reason;
        return [left.value, right.value];
    }
    if (right.status === "rejected") {
        const a = nextReadDelay(left.reason, 0, 0);
        const b = nextReadDelay(right.reason, 0, 0);
        if (a !== undefined && (b === undefined || b > a)) throw right.reason;
    }
    throw left.reason;
}

/** Per-view read budget. Keep it across form opens, never across workspaces. */
export class RunUpdates {
    #failures = 0;
    #waited = 0;
    #until = 0;
    paused = false;
    message = "";

    reset() {
        this.#failures = this.#waited = this.#until = 0;
        this.paused = false;
        this.message = "";
    }

    get remaining() {
        return Math.max(0, this.#until - Date.now());
    }

    interrupted(error: unknown): number | null {
        const delay = nextReadDelay(
            error,
            delays[this.#failures++],
            this.#waited,
        );
        if (delay === undefined) {
            this.paused = true;
            this.message =
                !isRetryableRead(error) && error instanceof Error
                    ? error.message
                    : managedUpdatesPaused;
            return null;
        }
        this.#until = Date.now() + delay;
        this.#waited += delay;
        this.message =
            delay === delays[0]
                ? managedUpdatesInterrupted
                : `Updates interrupted. Retrying in ${delay / 1000} seconds.`;
        return delay;
    }
}
