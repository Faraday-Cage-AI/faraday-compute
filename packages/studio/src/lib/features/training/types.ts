import type { CustomerCompute } from "./customer-compute.ts";

export interface TrainingDrafts {
    items: Record<string, unknown>[];
    errors: unknown[];
    truncated: boolean;
}

/** A base or reward model the compute profile offers. */
export interface ManagedCatalogModel {
    name: string;
    sha256?: string;
    kind?: "causal-lm" | "reward-model";
    /** Training method names, such as "sft". */
    methods: string[];
    license_ref?: string;
}

/** A trained reward model a GRPO run can score with. */
export interface ManagedRewardModel {
    name: string;
    label?: string;
    /** The run that trained it. */
    run_id?: string;
    /** Where its preferences came from, such as "human" or "synthetic". */
    feedback_origin?: string;
    /** The dataset it was trained on. A GRPO run must use the same one. */
    dataset?: string;
    /** The base models it can score. */
    models?: string[];
    [key: string]: unknown;
}

export interface ManagedComputeHolds {
    active_usd: string;
    finished: {
        total_usd: string;
        training_usd: string;
        serving_usd: string;
        run_count: number;
        items: { run_id: string; held_usd: string; operator?: "go" }[];
    };
}

/** What the tenant may still spend on managed compute. */
export interface ManagedComputeAllowance {
    available_usd?: string;
    held_usd?: string;
    limit_usd?: string;
    recorded_charges_usd?: string;
    active_runs: number;
    max_active_runs: number;
    /** No more runs can be recorded. */
    history_full?: boolean;
    [key: string]: unknown;
}

/** The tenant's remaining inference requests. */
export interface ManagedInferenceAllowance {
    enabled?: boolean;
    remaining_requests?: number;
    [key: string]: unknown;
}

/** Decimal strings, so allowances can be computed in exact micro units. */
export interface ManagedComputeRate {
    instance_types?: string[];
    hourly_usd: string;
    run_overhead_usd?: string;
    cleanup_seconds?: number;
    source_ref?: string;
    scope?: string;
    /** Prices alone do not change the automatic pool hold. */
    gpu_rates?: {
        region?: string;
        reviewed_on?: string;
        training: Record<string, string>;
        serving: Record<string, string>;
        pinned_training_hourly_usd?: Record<string, string>;
    };
}

export interface ManagedCatalog {
    workspace_policy?: {
        tenant: string;
        workspace_role: "admin" | "operator" | "viewer";
        synthetic_only: boolean;
        eval_suites: boolean;
    };
    customer_compute?: CustomerCompute;
    /** A bound operator holding its lock without a running dispatcher. */
    customer_setup_only?: true;
    /** The bound request ledger needs review. Active runs may still incur charges. */
    inference_budget_unavailable?: true;
    customer_budget?: {
        name: string;
        status:
            "missing" | "paused" | "wrong_project" | "unavailable" | "ready";
    };
    compute?: {
        profile_sha256?: string;
        serve_saved?: boolean;
        [key: string]: unknown;
    };
    local_lora?: boolean;
    local_dataset_lora?: boolean;
    save_after_evaluation?: boolean;
    start_from_weights?: boolean;
    evaluation_only?: { base: boolean; checkpoint: boolean };
    idle_limit_seconds?: number;
    short_answers?: boolean;
    models: unknown[];
    training_options?: { method: string; models: string[] }[];
    session_defaults?: {
        sft_model: string;
        sft_steps: number;
        metric: string;
        idle_seconds: number;
        serving_requests: number;
    };
    available?: boolean;
    /** Why managed compute is unavailable. */
    reason?: string;
    profile?: string;
    /** "aws-sagemaker", "kubernetes" or "local-qualification". */
    execution?: string;
    project?: string;
    /** Both shortest guided text stages, including cleanup. Excludes storage and requests. */
    minimum_text_compute_usd?: string;
    pinned_text_minimum?: {
        instance_type: string;
        minimum_text_compute_usd: string;
        minimum_text_budget_blocks: ManagedCatalog["minimum_text_budget_blocks"];
    };
    /** Failed monthly scopes at that minimum, including any incremental checkpoint reserve. */
    minimum_text_budget_blocks?:
        | (Required<Extract<CapacityBlock, { required_usd: string }>> & {
              reason: "workspace" | "project";
          })[]
        | null;
    compute_rate?: ManagedComputeRate;
    /** Shorter suggested saved-model window based on available compute only. */
    serving_preview_seconds?: number;
    time_limits?: { training_seconds?: number; serving_seconds?: number };
    compute_allowance?: ManagedComputeAllowance;
    compute_holds?: ManagedComputeHolds;
    inference_allowance?: ManagedInferenceAllowance | null;
    /** Only synthetic preferences may train a reward model. */
    synthetic_only?: boolean;
    reviewed_sft_only?: boolean;
    reviewed_dpo?: boolean;
    auto_recipe?: boolean;
    customer_uploads?: boolean;
    customer_sft_only?: boolean;
    customer_preferences?: boolean;
    /** Trained reward models. Without it, reward models are listed in `models`. */
    reward_models?: ManagedRewardModel[];
    [key: string]: unknown;
}

/** What a run was asked to do, as the API echoes it back. */
export interface ManagedRunRequestRecord {
    weights_from?: StartingWeights;
    instance_type?: string;
    name: string;
    model: string;
    source?: { kind: string; id: string };
    recipe: { method: string; max_steps?: number; [key: string]: unknown };
    evaluation?: Record<string, unknown>;
    max_training_usd?: string;
    max_serving_usd?: string;
    training_timeout_seconds?: number;
    serving_seconds?: number;
    serving_requests?: number;
    [key: string]: unknown;
}

/** A held-out evaluation result of a run or trained model. */
export interface ManagedEvaluationResult {
    raw_orders?: {
        total: number;
        checked: number;
        false_release: number;
        missed_ship: number;
        invalid: number;
        min_score: number;
    };
    execution_contract?: { engine: string; version: string };
    model_requests?: number;
    latency_ms?: { p50: number; p95: number };
    passed: number;
    total: number;
    gate_passed?: boolean;
    score?: number;
    min_score?: number;
    metric?: string;
    errors?: number;
    failure_counts?: Record<string, number>;
    synthetic_test_rows?: { incorrect: number[]; errors: number[] };
    batches?: number;
    batch_size?: number;
    evaluation_elapsed_ms?: number;
    /** What the inference worker measured while loading, in milliseconds and bytes. */
    worker_metrics?: {
        runtime_load_ms?: number;
        weights_load_ms?: number;
        peak_allocated_bytes?: number;
        [key: string]: unknown;
    };
    [key: string]: unknown;
}

export type RecheckScore = {
    run_id: string;
    passed: number;
    total: number;
    gate_passed: boolean;
    max_tokens: number;
};

/** What the worker has reported so far. Every part appears once it exists. */
export interface ManagedProgress {
    training?: {
        steps: number;
        training_loss?: number;
        learning_kind?: string;
        workflow_counts?: {
            supervised_steps: number;
            policy_updates: number;
            rollouts: number;
        };
        [key: string]: unknown;
    };
    artifact?: { kind?: string; [key: string]: unknown };
    evaluation?: ManagedEvaluationResult;
    endpoint?: {
        model?: string;
        max_concurrency?: number;
        [key: string]: unknown;
    };
    /** How long the inference endpoint took to start, in milliseconds. */
    endpoint_startup_ms?: number;
    reason?: string;
    /** Unix seconds. */
    lease_expires_at?: number;
    provider_status?: string;
    check_interrupted_training?: boolean;
    capacity_retry?:
        | { run_id: string }
        | { blocked: "expired" | "budget" | "stopped" | "review" };
    /** The latest reported optimizer observations. `digest` changes with them. */
    training_metrics?: {
        steps?: number;
        digest?: string;
        [key: string]: unknown;
    };
    [key: string]: unknown;
}

/** One compute stage's allowance, hold and recorded charge, as decimal strings. */
export interface ManagedComputeCharge {
    stage: string;
    reserved_usd?: string | null;
    held_usd?: string | null;
    recorded_charge_usd?: string | null;
    [key: string]: unknown;
}

/** A stage's GPU instance, hourly rate and estimated total, as decimal strings. */
export interface ManagedComputeEstimate {
    basis?: "kubernetes_job";
    startup_ms?: number;
    instance?: string;
    hourly_usd?: string;
    estimated_usd?: string | null;
    [key: string]: unknown;
}

interface WarmSchedule {
    ready_at?: number;
    prewarm_at?: number;
    l4_only?: boolean;
}
interface InferenceWindow {
    prompt_tokens: number;
    completion_tokens: number;
    estimated_usd: string;
    effective_usd_per_million: string;
}

export type CapacityBlock =
    | { reason: "active_runs" }
    | { reason: "model_files" }
    | {
          reason: "compute" | "requests" | "workspace" | "project";
          shortfall_usd?: string;
          over_limit_usd?: string;
          available_usd: string;
          required_usd: string;
      };

/** Advisory match only. A fresh serving quote is required before any new hold. */
export type SavedModelMatch = {
    run_id: string;
    artifact_sha256: string;
    compute_hold_usd: string;
} & (
    | { action: "start"; serving_seconds: number; serving_requests: number }
    | { action: "reuse" | "wait"; session_id: string }
    | { action: "saved" }
);

export interface StartingWeights {
    run_id: string;
    catalog_sha256: string;
    model_sha256: string;
    artifact_sha256: string;
    test_sha256: string;
}

export interface ManagedWorkflow {
    development_samples?: import("./samples.ts").SamplePlan;
    version_sha256: string;
    profile_sha256: string;
    training_file_sha256: string;
    model_sha256: string;
    test_file_sha256: string | null;
    harness_sha256: string | null;
    engine: "text" | "harbor" | "reward";
    raw_order_check: boolean;
    metric: string | null;
    minimum: number | null;
    serving_requests: number;
    stages: {
        data: string;
        training: string;
        evaluation?: string;
        deployment?: string;
        budget: string;
    };
    limits_usd: {
        training: string;
        evaluation_and_serving: string;
        requests: string;
        combined: string;
        archive?: string;
        capacity_retry?: string;
    };
}

export interface EvaluationCase {
    row: number;
    result: "correct" | "incorrect" | "error";
    batch: number;
    latency_ms: number;
    estimated_call_usd: string | null;
}

export interface ManagedRun extends WarmSchedule {
    /** Independent checkpoint evidence, never an original evaluation or serving gate. */
    checkpoint_recovery?: {
        parent_run_id: string;
    } & (
        | { state: "review_evaluation" | "review_retry" }
        | {
              state: "graded";
              evaluation_run_id: string;
              recheck_score: RecheckScore;
          }
    );
    evaluation_cases?: EvaluationCase[];
    gpu_rates?: ManagedComputeRate["gpu_rates"];
    customer_compute?: CustomerCompute;
    private_steps?: boolean;
    workflow?: ManagedWorkflow;
    next_action?: string;
    inference_cost?: {
        startup_estimated_usd?: string;
        traffic?: {
            basis: "estimated" | "recorded" | "unpriced";
            session_usd?: string;
            session_seconds?: number;
            requests: number;
            completed: number;
            shadow_requests: number;
            prompt_tokens?: number;
            completion_tokens?: number;
            usd_per_million?: string;
            usd_per_1000_completed?: string;
            request_seconds?: number;
            request_estimated_usd?: string;
            request_estimated_usd_per_million?: string;
        };
        graded?: {
            total: number;
            passed: number;
            errors: number;
            estimated_usd: string;
            usd_per_1000_passed: string | null;
            usd_per_1000_passed_with_startup: string | null;
        };
        delivery?: {
            requests: number;
            completed: number;
            estimated_usd_per_1000_completed: string | null;
        };
        evaluation?: InferenceWindow;
        session?: InferenceWindow & { served_requests: number };
    };
    id: string;
    tenant?: string;
    created_at?: string;
    updated_at?: string;
    /** Such as "queued", "training", "serving" or "stopped". */
    phase?: string;
    /** A serving worker may still reject requests when paused, busy or out of budget. */
    request_state?: string;
    /** Increases with every change, so an older copy never replaces a newer one. */
    revision?: number;
    request?: ManagedRunRequestRecord;
    stop_requested?: boolean;
    compute?: ManagedComputeCharge[];
    /** Usage-based estimates by stage, such as "training" and "serving". */
    compute_estimates?: Record<string, ManagedComputeEstimate>;
    learning_draft?: {
        id: string;
        digest: string;
        revision: number;
        name: string;
    };
    /** Set on inference sessions: the run whose saved weights this session serves. */
    serving_from?: string;
    evaluation_only?: "base" | "checkpoint";
    progress?: ManagedProgress;
    [key: string]: unknown;
}

/** A run response with every part `upsertManagedRun` requires. */
export type CheckedManagedRun = ManagedRun &
    Required<Pick<ManagedRun, "revision" | "request" | "progress" | "compute">>;

/** A submission whose response was interrupted. */
export interface ManagedPending {
    /** Earliest local time for a receipt check or explicit resubmission. */
    retryAt?: number;
    /** Serialize the initial write, status checks and explicit retries across views. */
    operation?: "submitting" | "checking" | "retrying";
    workflow?: string;
    /** Retry against the reviewed model and compute settings, even after a refresh. */
    profile?: string;
    /** The run ID the client chose, as submitted. */
    id: string;
    /** The serialized body, sent again unchanged by a retry. */
    body: string;
    path: string;
    /** The connection it was sent on. A new connection cannot retry it. */
    epoch: number;
}

export interface ManagedState {
    /** Gateway delays belong to this workspace and survive tab changes. */
    listUpdates: import("./run-updates.ts").RunUpdates;
    refreshingProfile?: boolean;
    draftUpload?: import("./drafts.ts").DraftTarget & { epoch: number };
    catalog: ManagedCatalog | null;
    items: ManagedRun[];
    tab: "runs" | "recorded" | "drafts";
    filter: "all" | "active" | "inactive";
    model: string;
    checkedAt: number | null;
    /** A submission whose response was interrupted, kept so it can be checked or retried. */
    pending: ManagedPending | null;
    error: string;
}

/** A run submission body. `id` is the run ID the client chose. */
export interface ManagedSubmission {
    id: string;
    [key: string]: unknown;
}

export interface SessionCosts {
    hourly_usd?: string;
    cleanup_seconds?: number;
    serving_seconds: number;
    max_serving_usd: string;
    l4_only?: boolean;
    instance_type?: string;
    gpu_rates?: ManagedComputeRate["gpu_rates"];
    session_pricing?: {
        overhead_usd: string;
        options: {
            instance_type?: string;
            hourly_usd: string;
            full_session_usd: string;
        }[];
    };
}

/** The cost review of serving saved weights again, valid for these exact limits. */
export interface ManagedServeQuote extends WarmSchedule, SessionCosts {
    execution?: string;
    profile_sha256?: string;
    customer_compute?: CustomerCompute;
    action: "start";
    run_id: string;
    artifact_sha256?: string;
    serving_requests: number;
    idle_seconds?: number;
    inference_reserve_per_request_usd: string;
    quote_sha256: string;
    /** How long the first serving of these weights took to start, in milliseconds. */
    original_startup_ms?: number;
    /** How many requests the endpoint serves at once. */
    max_concurrency?: number;
}

/** A session already attached to these weights has no start token. */
export type ManagedServeOffer =
    | ManagedServeQuote
    | {
          action: "reuse" | "wait" | "inspect";
          execution?: string;
          profile_sha256?: string;
          customer_compute?: CustomerCompute;
          artifact_sha256?: string;
          run_id: string;
          serving: WarmSchedule & {
              session_id: string;
              session_phase?: string;
              state?: string;
              available?: boolean;
          };
          additional_compute_hold_usd: string;
      };

/** A saved learning draft, as the run form and draft form need it. */
export interface LearningDraft {
    id: string;
    digest: string;
    revision?: number;
    spec: {
        name?: string;
        method: string;
        max_steps?: number;
        model_choice?: string | null;
        source?: { kind: string; id: string } | null;
        [key: string]: unknown;
    };
    source?: Record<string, unknown> | null;
    plan_id?: string | null;
    ready_for_setup?: boolean;
    [key: string]: unknown;
}

export interface TrainingRecords {
    items: Record<string, unknown>[];
    errors: unknown[];
    next_cursor: unknown;
    error: string;
}
