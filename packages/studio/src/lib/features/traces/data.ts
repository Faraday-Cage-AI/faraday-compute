import type { ApiOptions } from "#lib/api/request.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { applyTraceRead, beginTraceRead, currentTraceRead } from "./live.ts";
import type { TraceRetention } from "./types.ts";

export function traceRetentionRequest(
    studio: Studio,
    options: ApiOptions = {},
): Promise<TraceRetention> {
    return studio
        .api<TraceRetention>("/v1/traces/retention", options)
        .catch(() => ({
            state: "unavailable",
            inbox: null,
            last_cleanup: null,
        }));
}

export interface TraceRefreshOptions {
    /** Checked after the reads settle. False discards the result. */
    current?: () => boolean;
    timeoutMs?: number;
}

const statusOf = (reason: unknown) =>
    (reason as { status?: unknown } | null)?.status;

/** Reads the trace inbox, delivery, credentials and retention together. */
export async function refreshTraceData(
    studio: Studio,
    { current = () => true, timeoutMs = 10000 }: TraceRefreshOptions = {},
): Promise<boolean> {
    const read = beginTraceRead(studio);
    // A fast failure must not start a retry while the other reads are pending.
    const results = await Promise.allSettled([
        studio.api("/v1/traces", { timeoutMs }),
        studio.api("/v1/inference/trace-delivery", { timeoutMs }),
        studio.api("/v1/trace-credentials", { timeoutMs }),
        traceRetentionRequest(studio, { timeoutMs }),
    ]);
    const failures = results.filter(
        (result): result is PromiseRejectedResult =>
            result.status === "rejected",
    );
    const failure =
        failures.find((result) => statusOf(result.reason) === 401) ||
        failures.find((result) => statusOf(result.reason) === 403) ||
        failures[0];
    const [traces, traceDelivery, traceCredentials, traceRetention] = results;
    if (failure) {
        if (
            currentTraceRead(studio, read) &&
            current() &&
            traceRetention.status === "fulfilled"
        ) {
            studio.traceRetention = traceRetention.value;
        }
        throw failure.reason;
    }
    if (!current()) return false;
    const value = <T>(result: PromiseSettledResult<T>) =>
        result.status === "fulfilled" ? result.value : undefined;
    return applyTraceRead(studio, read, {
        traces: value(traces),
        traceDelivery: value(traceDelivery),
        traceCredentials: value(traceCredentials),
        traceRetention: value(traceRetention),
    });
}
