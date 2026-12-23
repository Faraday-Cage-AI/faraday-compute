import type { InferenceEndpoint } from "#lib/features/inference/types.ts";
import type {
    BenchmarkPlan,
    BenchmarkSpec,
    EnvironmentReport,
} from "../types.ts";

/** A diagnostic the server attaches to a preview, admission or run. */
export interface ComparisonIssue {
    code?: string;
    message?: string;
    next_step?: string;
    endpoint?: string;
    budget?: string;
    /** Monthly limit diagnostics returned only to budget administrators. */
    available_usd?: string;
    required_usd?: string;
}

/** The comparison choices the benchmark form sends. */
export interface ComparisonSpec extends BenchmarkSpec {
    prompt_search?: boolean;
    blind_review?: boolean;
    models?: string[];
    protocol?: string;
    split?: string;
    max_cases?: number | "all";
    max_requests?: number;
    repetitions?: number;
    concurrency?: number;
    warmup_cases?: number;
    seed?: number;
    deadline_seconds?: number;
    task_deadline_ms?: number;
    /** Providers whose personal API keys the run needs, such as "openai". */
    personal_providers?: string[];
}

/** The background comparison worker's availability. */
export interface ComparisonWorker {
    running?: boolean;
    accepting?: boolean;
    last_error?: unknown;
    active?: number;
    queued?: number;
    available_slots?: number;
    max_active?: number;
    checked_at?: string;
    [key: string]: unknown;
}

export interface CaptureContract {
    mode?: string;
    fields?: string[];
    retention_days?: number;
}

export interface ModelContract {
    model_revision?: string;
    chat_template_ref?: string;
    chat_template_sha256?: string;
}

/** A preview plan with the fields the review shows. */
export interface ComparisonPlan extends BenchmarkPlan {
    dataset_id?: string;
    model_requests_made?: number;
    batches?: {
        id: number;
        variant?: string;
        prompt_prefix?: string;
        constant_ceiling?: number;
    }[];
    spec?: ComparisonSpec;
    worker?: ComparisonWorker | null;
    issues?: ComparisonIssue[];
    blockers?: string[];
    test_used?: boolean;
    resume?: {
        run_id: string;
        retry_timeouts?: boolean;
        remaining_requests: number;
        remaining_by_model: Record<string, number>;
        previous_requests: number;
        unresolved_cases: number;
    };
    unique_tasks_per_model?: number;
    cases_per_model?: number;
    measured_cases_per_model?: number;
    maximum_model_requests?: number;
    evidence_kind?: string;
    budgets?: Record<
        string,
        { reserved_usd?: unknown; available_usd?: unknown }
    >;
    model_contracts?: Record<string, ModelContract>;
    template_evidence?: string;
    capture_contracts?: Record<string, CaptureContract>;
    regrade_capture?: Record<
        string,
        "capture_off" | "metadata_only" | "output_excluded" | "output_requested"
    >;
}

export interface ComparisonExecution {
    state?: string;
    reason?: string;
    issues?: ComparisonIssue[];
    started_at?: string;
    finished_at?: string;
}

export interface ComparisonSummary {
    model: string;
    passed: number;
    coverage_gaps: number;
    completed_cases: number;
    planned_cases: number;
}

export interface ComparisonCase {
    passed?: boolean;
    batch_id?: number;
    model?: string;
    task_id?: string;
    status?: string;
    phase?: string;
    repetition?: number;
    tokens?: number;
    usage_complete?: boolean;
    estimated_token_cost_usd?: string | number | null;
}

export interface MeasuredCost {
    complete?: boolean;
    usd_per_passed_task?: string | number | null;
    held_usd?: string | number | null;
    recorded_charges_usd?: string | number | null;
}

export interface MetricRow {
    model: string;
    complete?: boolean;
    passed?: number;
    planned_cases?: number;
    completed_cases?: number;
    coverage_gaps?: number;
    pass_rate?: number | null;
    request_failures?: number;
    rollout_ms?: {
        complete?: boolean;
        p50?: number | null;
        p95?: number | null;
    };
    model_cost?: MeasuredCost;
    token_estimate?: {
        complete?: boolean;
        usd_per_passed_task?: string | number | null;
    };
    throughput?: { complete?: boolean; trials_per_second?: number | null };
}

export interface ComparisonMetrics {
    attribution_known?: boolean;
    rows?: MetricRow[];
}

/** One recorded request attempt of a comparison run. Metadata only. */
export interface RequestEvidence {
    id: string;
    endpoint?: string;
    task_id?: string;
    step?: string | number;
    status?: string;
    ledger_recorded?: boolean;
    review_budget?: string;
    attempted_at?: string;
    budget?: {
        name?: string;
        held_usd?: string | number | null;
        recorded_charge_usd?: string | number | null;
        estimated_usd?: string | number | null;
    } | null;
    failure?: ComparisonIssue;
    captured_trace?: { id: string; status?: string } | null;
    [key: string]: unknown;
}

export interface RequestCosts {
    held_usd?: string | number | null;
    recorded_charges_usd?: string | number | null;
    awaiting_charge_review?: number;
    unrecorded_accounting?: number;
}

/** A comparison run as `/v1/environments/reports/{id}` returns it. */
export interface ComparisonReport extends EnvironmentReport {
    prompt_search?: {
        constant_ceiling?: number | null;
        complete: boolean;
        selected: string | null;
        prefix: string | null;
        reason: "perfect" | "limit" | null;
        rounds: {
            variant: string;
            passed: number;
            lost: number;
            accepted: boolean;
            elapsed_ms: number;
        }[];
    };
    id?: string;
    status?: string;
    plan?: ComparisonPlan;
    execution?: ComparisonExecution;
    resume?: ComparisonPlan["resume"];
    continuation_available?: boolean;
    retryable_timeouts?: number;
    stop_reason?: string;
    summary?: ComparisonSummary[];
    cases?: ComparisonCase[];
    responses_received?: number;
    request_accounting?: {
        pending?: number;
        reserved_attempts?: number;
        unknown?: number;
        failed?: number;
        not_reserved?: number;
    };
    request_issues?: ComparisonIssue[];
    request_evidence?: RequestEvidence[];
    request_costs?: RequestCosts | null;
    evidence_checked_at?: string;
    comparison_metrics?: ComparisonMetrics | null;
    meaning?: string;
    created_at?: string;
}

export interface PairedMetric {
    key: string;
    baseline?: number | null;
    candidate?: number | null;
    difference?: number | null;
    interval?: { low: number; high: number } | null;
    reason?: string;
    direction?: string;
}

/** Saved results of a run paired against a baseline model. */
export interface PairedComparison {
    run_id?: string;
    baseline?: string;
    models?: string[];
    state?: string;
    reason?: string;
    groups?: number;
    trials_per_model?: number;
    evidence_kind?: string;
    checked_at?: string;
    method?: { minimum_groups?: number };
    cost_assumptions?: {
        state?: string;
        kind?: string;
        revision?: number;
        monthly_tasks?: number;
    };
    rows?: { candidate: string; metrics: PairedMetric[] }[];
}

/** The fields of an endpoint a comparison reads. */
export interface ComparisonEndpointConfig {
    name?: string;
    model?: string;
    provider?: string;
    tool_calling?: string;
    base_url?: string;
    data_policy_ref?: string;
    aws?: { inference_profile?: { destination_regions?: string[] } };
}

export const endpointConfig = (
    endpoint: InferenceEndpoint | undefined,
): ComparisonEndpointConfig =>
    (endpoint?.config ?? {}) as ComparisonEndpointConfig;

/** A workflow environment as the list returns it. */
export interface ComparisonEnvironment {
    id: string;
    project?: string;
    dataset_id?: string;
    name?: string;
    counts?: { dev?: number; test?: number };
    evidence_kind?: string;
    source_eligibility?: { usable?: boolean } | null;
}
