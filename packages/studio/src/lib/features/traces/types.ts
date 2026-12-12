export interface TraceRecord {
    id: string;
    project: string;
    status: string;
    body: Record<string, unknown>;
    [key: string]: unknown;
}

export interface TracePage {
    items: TraceRecord[];
    /** Absent only before the first inbox read. */
    errors?: unknown[];
    next_cursor: number | null;
}

export type TraceDelivery = Record<string, unknown>;

export interface TraceRetention {
    state: string;
    inbox: unknown;
    last_cleanup: unknown;
    [key: string]: unknown;
}

export interface TraceCredentials {
    items: Record<string, unknown>[];
    errors: unknown[];
}

export type TraceEnvironmentPreview = Record<string, unknown>;

export type TraceLivePhase =
    "idle" | "checking" | "current" | "retrying" | "stopped";

export interface TraceLiveState {
    checkedAt: number | null;
    phase: TraceLivePhase;
    paused: boolean;
    history: boolean;
    needsCheck: boolean;
    /** Milliseconds until the next retry while retrying. */
    delay: number | null;
}
