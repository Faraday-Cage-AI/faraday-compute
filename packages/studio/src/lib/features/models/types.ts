import type { ManagedEvaluationResult } from "#lib/features/training/types.ts";

/** Whether the model can take inference requests now, and why not. */
export interface TrainedModelServing {
    available: boolean;
    /** The inference model name to send requests to. */
    model?: string | null;
    /** Such as "serving", "not_serving" or "expired". */
    state?: string;
    /** Unix seconds when the serving lease ends. */
    expires_at?: number | null;
    idle_expires_at?: number | null;
    hourly_usd?: number | string | null;
    /** The inference session starting or serving these weights. */
    session_id?: string | null;
    /** Such as "queued", "staging", "candidate" or "evaluating" while the session starts. */
    session_phase?: string | null;
    evaluation_only?: "base" | "checkpoint";
    prewarm_at?: number;
    ready_at?: number;
    l4_only?: boolean;
    /** Requests the serving session still allows. */
    requests_remaining?: number | null;
    funded_requests?: number;
    /** Whole prompt holds covered by the shared and monthly budgets. */
    budget_requests_remaining?: number | null;
    /** Prompts one batch may hold now; 0 while a request is in flight. */
    max_batch_size?: number | null;
    /** Requests the session is processing now. */
    in_flight?: number | null;
    /** Dollars held per request while it runs, such as "0.01". */
    request_hold_usd?: string | number | null;
    /** The most output tokens one request may ask for. */
    max_output_tokens?: number | null;
    [key: string]: unknown;
}

export interface CheckpointMetadata {
    project: string;
    owner: "mine" | "member" | "operator" | "unknown";
    lora_rank: number | null;
    evidence_kind: "synthetic" | "customer";
    starting_point: "base" | "checkpoint";
}

export interface TrainedModel {
    metadata?: CheckpointMetadata;
    id: string;
    name: string;
    source: {
        id?: string;
        kind?: string;
        name?: string;
        evidence_kind?: string;
        [key: string]: unknown;
    };
    access: {
        allowed?: boolean;
        state?: string;
        detail?: string;
        [key: string]: unknown;
    };
    serving: TrainedModelServing;
    created_at?: string;
    updated_at?: string;
    revision?: number;
    /** The training run's phase, such as "stopped" or "serving". */
    phase?: string;
    base_model?: string;
    base_sha256?: string;
    weights_from?: import("#lib/features/training/types.ts").StartingWeights;
    method?: string;
    kind?: "causal-lm" | "reward-model";
    /** Size at publication. A missing receipt cannot be treated as zero bytes. */
    storage?: {
        project: string;
        archive_bytes: number;
        usd_per_gib_month?: string;
        estimated_monthly_usd?: string;
    };
    artifact_sha256?: string;
    model_sha256?: string;
    training?: {
        max_length?: number;
        sample_every_steps?: number;
        steps?: number;
        training_loss?: number;
        learning_kind?: string;
    };
    /** Recorded size of the approved synthetic test split, before any sample limit. */
    held_out_cases?: number;
    evaluation?: ManagedEvaluationResult | null;
    /** An ungraded private export can only check its original held-out split. */
    first_evaluation?: {
        test_sha256: string;
        metric: string;
        min_score: number;
        held_out: number;
        max_samples: number;
    };
    evaluation_run_id?: string;
    /** A separate receipt for an export whose original run could not be graded. */
    recheck_score?: {
        run_id: string;
        passed: number;
        total: number;
        gate_passed: boolean;
        max_tokens: number;
    };
    /** A fresh, gated session may retry an AWS provisioning failure. */
    capacity_retry?: {
        serving_seconds: number;
        serving_requests: number;
        idle_seconds: number;
    };
    /** The active inference session serving these weights. */
    serving_session?: string;
    /** Set when this record is itself an inference session of another run. */
    serving_from?: string;
    /** How long the first serving session took to start, in milliseconds. */
    original_startup_ms?: number | null;
    manifest_path?: string;
    files_verified_now?: boolean;
    checked_at?: unknown;
    [key: string]: unknown;
}

export type ModelFilters = Partial<
    Record<
        | "kind"
        | "dataset_id"
        | "base_model"
        | "method"
        | "evaluation"
        | keyof CheckpointMetadata,
        string
    >
>;

export interface ModelInventory {
    /** New runs from this workspace whose results have yet to reach the list. */
    awaiting: string[];
    trainingError: boolean;
    filters: ModelFilters;
    items: TrainedModel[];
    errors: unknown[];
    next_cursor: number | null;
    query: string;
    checked_at: unknown;
    loaded: boolean;
    loading: boolean;
    error: string;
    /** Increments with each read, so only the latest read applies. */
    request: number;
    /** The last session status read failed; the next one waits longer. */
    sessionError: boolean;
    /** A session status read is in flight. */
    watching: boolean;
    /** Which active session the next status read checks, in turn. */
    sessionIndex: number;
}
