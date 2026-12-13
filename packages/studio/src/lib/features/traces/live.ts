import { transportError } from "#lib/api/errors.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type {
    TraceCredentials,
    TraceDelivery,
    TraceLiveState,
    TracePage,
    TraceRecord,
    TraceRetention,
} from "./types.ts";

/** Poll key of the trace inbox watch, started with scope `"page"`. */
export const traceWatchPoll = "traces.watch";

// Per Studio instance, so a read started for one connection never satisfies another.
const readSequences = new WeakMap<Studio, number>();

export interface TraceRead {
    sequence: number;
    epoch: number;
}

export interface TraceReadData {
    traces: unknown;
    traceDelivery: unknown;
    traceCredentials: unknown;
    traceRetention: unknown;
}

export function newTraceLiveState(): TraceLiveState {
    return {
        checkedAt: null,
        phase: "idle",
        paused: false,
        history: false,
        needsCheck: true,
        delay: null,
    };
}

export function beginTraceRead(studio: Studio): TraceRead {
    const sequence = (readSequences.get(studio) ?? 0) + 1;
    readSequences.set(studio, sequence);
    return { sequence, epoch: studio.epoch };
}

export function currentTraceRead(studio: Studio, read: TraceRead): boolean {
    return (
        read.sequence === (readSequences.get(studio) ?? 0) &&
        read.epoch === studio.epoch &&
        studio.connected
    );
}

function isTraceRow(row: unknown): row is TraceRecord {
    if (!row || typeof row !== "object") return false;
    const { id, project, status, body } = row as Record<string, unknown>;
    return (
        typeof id === "string" &&
        typeof project === "string" &&
        typeof status === "string" &&
        Boolean(body) &&
        typeof body === "object" &&
        !Array.isArray(body)
    );
}

export function validateTracePage(page: unknown): asserts page is TracePage {
    const value = (page && typeof page === "object" ? page : {}) as Record<
        string,
        unknown
    >;
    const { items, errors, next_cursor: cursor } = value;
    if (
        !page ||
        !Array.isArray(items) ||
        items.length > 100 ||
        !Array.isArray(errors) ||
        !(
            cursor === null ||
            (Number.isSafeInteger(cursor) && (cursor as number) > 0)
        ) ||
        !items.every(isTraceRow)
    ) {
        throw transportError(true);
    }
}

export function applyTraceRead(
    studio: Studio,
    read: TraceRead,
    data: TraceReadData,
): boolean {
    if (!currentTraceRead(studio, read)) return false;
    validateTracePage(data.traces);
    const credentials = data.traceCredentials as { items?: unknown } | null;
    const delivery = data.traceDelivery;
    if (
        !Array.isArray(credentials?.items) ||
        !delivery ||
        typeof delivery !== "object" ||
        Array.isArray(delivery)
    ) {
        throw transportError(true);
    }
    studio.traces = data.traces;
    studio.traceDelivery = delivery as TraceDelivery;
    studio.traceCredentials = data.traceCredentials as TraceCredentials;
    studio.traceRetention = data.traceRetention as TraceRetention | null;
    Object.assign(studio.traceLive, {
        checkedAt: Date.now(),
        phase: "current",
        history: false,
        needsCheck: false,
        delay: null,
    });
    return true;
}

export function stopTraceWatch(studio: Studio): void {
    studio.polls.stop(traceWatchPoll);
}

export function tracePageChanged(studio: Studio): void {
    stopTraceWatch(studio);
    readSequences.set(studio, (readSequences.get(studio) ?? 0) + 1);
    Object.assign(studio.traceLive, {
        history: false,
        needsCheck: true,
        phase: "idle",
        delay: null,
    });
}
