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

/** An environment plan built from reviewed traces; `epoch` drops it after a workspace change. */
export interface TraceEnvironmentPreview {
    plan: Record<string, unknown>;
    epoch: number;
    started: boolean;
}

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

/** The capture policy an application credential is issued for. */
export type TraceCapturePolicy = {
    project: string;
    workflow: string;
    source_kind: string;
    source_ref: string;
    evidence_kind: string;
    consent?: {
        fields: string[];
        retention_days?: number;
        redaction_ref?: string;
        policy?: Record<string, unknown>;
        [key: string]: unknown;
    } | null;
    [key: string]: unknown;
};

/** An application credential as `/v1/trace-credentials` returns it, without its secret. */
export type TraceCredential = {
    id: string;
    name: string;
    status: string;
    capture: TraceCapturePolicy;
    used: number;
    max_records: number;
    records_per_minute: number;
    expires_at: string;
    created_at?: string;
    created_by?: string;
    last_used_at?: string | null;
    events?: unknown[];
    [key: string]: unknown;
};

/** The response of issuing a credential: the record and its one-time secret. */
export type IssuedTraceCredential = TraceCredential & { token: string };
