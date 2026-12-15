/** Token counts and latency of one arm of a comparison target. */
export interface ReportArm {
    score?: number;
    errors?: number;
    latency_ms?: { p95?: number; [key: string]: unknown };
    tokens?: { prompt?: number; completion?: number };
    [key: string]: unknown;
}

/** One model endpoint of a paired comparison, with and without the lessons. */
export interface ReportTarget {
    model?: string;
    model_revision?: string;
    baseline?: ReportArm;
    with_lessons?: ReportArm;
    score_gain?: number;
    gate_passed?: boolean;
    gate_reasons?: string[];
    [key: string]: unknown;
}

export interface EvaluationReport {
    id?: string;
    capability_id?: string;
    created_at?: string;
    /** Model endpoints compared, by name. */
    targets?: Record<string, ReportTarget>;
    /** Where the test cases came from, such as "customer" or "synthetic". */
    evidence_kind?: string;
    /** How the models were reached: "http", or "fixture" for a simulated run. */
    transport?: string;
    gate_passed?: boolean;
    activation_eligible?: boolean;
    thresholds?: { min_score?: number; [key: string]: unknown };
    coverage?: { gate_reasons?: string[]; [key: string]: unknown };
    [key: string]: unknown;
}

/** A load test as `GET /v1/learning/load-tests` lists it. */
export interface LoadTest {
    id?: string;
    created_at?: string;
    status?: string;
    transport?: string;
    evidence_kind?: string;
    targets?: number;
    concurrency?: number;
    settled?: number;
    planned?: number;
    [key: string]: unknown;
}

/** One measured or warmup batch of a load test. */
export interface LoadBatch {
    phase?: string;
    target?: string;
    arm?: string;
    repetition?: number;
    case_ids?: string[];
    complete?: boolean;
    completed_per_second?: number | null;
    accepted_per_second?: number | null;
    summary?: {
        completed?: number;
        passed?: number;
        errors?: number;
        latency_ms?: { p50?: number | null; p95?: number | null };
    };
    [key: string]: unknown;
}

/** A load test's results as `GET /v1/learning/load-tests/{id}` returns them. */
export interface LoadTestResult {
    id?: string;
    status?: string;
    transport?: string;
    plan?: {
        evidence_kind?: string;
        requests_planned?: number;
        load?: { concurrency?: number; repetitions?: number };
        [key: string]: unknown;
    };
    summary?: {
        completed?: number;
        pending?: number;
        usage_complete?: boolean;
        reported_tokens?: { prompt?: number; completion?: number };
        [key: string]: unknown;
    };
    measured?: { unique_cases?: number; [key: string]: unknown };
    batches?: LoadBatch[];
    [key: string]: unknown;
}

/** One model's costs in saved cost assumptions. */
export interface PolicyModel {
    target?: string;
    model?: string;
    model_revision?: string;
    [key: string]: unknown;
}

/** Saved cost assumptions, frozen before a final comparison. */
export interface DecisionPolicy {
    id?: string;
    content?: {
        name?: string;
        models?: PolicyModel[];
        [key: string]: unknown;
    };
    [key: string]: unknown;
}

/** One model and arm of a scorecard. */
export interface ScorecardRow {
    target?: string;
    arm?: string;
    score?: number;
    confidence_interval_95?: number[];
    latency_ms?: { p95?: number };
    cost?: { usd_per_success?: number | null; [key: string]: unknown };
    criteria_passed?: boolean;
    [key: string]: unknown;
}

export interface ScorecardContent {
    name?: string;
    transport?: string;
    evidence_kind?: string;
    monthly_tasks?: number;
    price_date?: string;
    recommendation?: { action?: string; reasons?: string[] };
    rows?: ScorecardRow[];
    [key: string]: unknown;
}

/** A saved quality and cost comparison of a report under cost assumptions. */
export interface Scorecard {
    id?: string;
    content?: ScorecardContent;
    [key: string]: unknown;
}

/** What `GET /v1/release-check` returns. */
export interface ReleaseCheck {
    eligible?: boolean;
    score?: unknown;
    production_changed?: boolean;
    reasons?: string[];
    [key: string]: unknown;
}
