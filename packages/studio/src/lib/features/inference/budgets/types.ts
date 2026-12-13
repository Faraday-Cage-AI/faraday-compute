import type { InferenceRequestRecord } from "../types.ts";

/** A request's reservation in its budget, as `BudgetLedger.reservation` returns it. */
export interface RequestBudget {
    name: string;
    held_usd: string;
    recorded_charge_usd: string | null;
    estimated_usd: string | null;
    revision: number;
    [key: string]: unknown;
}

/** Who marked a pending request's outcome unknown, and the evidence they gave. */
export interface UnknownReview {
    actor: string;
    at: string;
    evidence_ref: string;
    [key: string]: unknown;
}

/** Request metadata with its budget accounting. */
export type ChargeRecord = InferenceRequestRecord & {
    started_at?: string;
    budget?: RequestBudget | null;
    unknown_review?: UnknownReview | null;
};

/** One page of a budget's unreconciled requests. */
export interface BudgetHolds {
    items: ChargeRecord[];
    next_cursor: number | null;
}

/** An audit entry of a budget. */
export interface BudgetEvent {
    seq: number;
    budget: string;
    request_id: string | null;
    at: string;
    action: string;
    detail: unknown;
    [key: string]: unknown;
}

export type RunnerState =
    "active" | "inactive" | "untracked" | "unavailable" | "not_pending";

/** `/v1/inference/requests/{id}/recovery`: whether a pending request may be marked unknown. */
export interface RecoveryPreview {
    request: ChargeRecord;
    expected_digest: string;
    runner_state: RunnerState | string;
    can_acknowledge: boolean;
    checked_at: string;
    [key: string]: unknown;
}

/** What a recovery or reconciliation write left behind, shown by `inference-charge-result`. */
export type ChargeResult =
    | { outcome: "unknown" | "recorded"; record: ChargeRecord }
    | { outcome: "unconfirmed"; error: string };
