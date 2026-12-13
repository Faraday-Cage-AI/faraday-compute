import type { SourceEligibility } from "../source-permission.ts";
import type { BenchmarkSpec } from "../types.ts";

/** A workflow environment as `GET /v1/environments/{id}` returns it. */
export interface WorkflowEnvironment {
    id: string;
    spec: { name: string; source_ref?: string; [key: string]: unknown };
    policy: {
        approved_by?: string;
        rights_ref?: string;
        principals?: string[];
        allowed_uses?: string[];
        [key: string]: unknown;
    };
    counts: { train: number; dev: number; test: number };
    group_counts: { train: number; dev: number; test: number };
    tool_names: string[];
    metric?: string;
    /** SHA-256 by file name. */
    files: Record<string, string>;
    boundary?: string;
    evidence_kind?: string;
    source_eligibility?: SourceEligibility | null;
    trace_source?: {
        export_id?: string;
        reviews: unknown[];
        [key: string]: unknown;
    } | null;
    [key: string]: unknown;
}

/** One kind of saved work in an environment's activity. */
export interface WorkflowCollection<T> {
    items: T[];
    errors: unknown[];
    truncated?: boolean;
    unreadable_records?: boolean | number;
    unavailable?: boolean;
}

export interface ActivityComparison {
    id: string;
    state: string;
    split?: string;
    protocol?: string;
    evidence_kind?: string;
    models: string[];
    created_at?: string;
    summary: {
        model: string;
        passed: number;
        planned_cases: number;
        completed_cases: number;
        coverage_gaps?: number;
    }[];
    request_costs: {
        held_usd: string | number | null;
        recorded_charges_usd: string | number | null;
        awaiting_charge_review?: number;
        unrecorded_accounting?: number;
    };
}

export interface ActivityDraft {
    id: string;
    spec: { name: string; method: string; model_choice?: string | null };
    revision: number;
    missing: string[];
    plan_id?: string | null;
}

export interface ActivityPlan {
    id: string;
    name: string;
    method: string;
    status: string;
    draft_revision?: number | null;
    compute_budget?: { max_compute_usd: string | number } | null;
}

/** The saved work for one data version, from `GET /v1/environments/{id}/activity`. */
export interface WorkflowActivity {
    source_eligibility: SourceEligibility;
    comparisons: WorkflowCollection<ActivityComparison>;
    drafts: WorkflowCollection<ActivityDraft>;
    plans: WorkflowCollection<ActivityPlan>;
    compute: { cluster_configured: boolean };
    checked_at?: string;
}

/** Final-test criteria as the server saves them. */
export interface EvaluationCriteria {
    min_pass_rate: string;
    min_independent_groups: number;
    independence_ref: string;
    independence_reviewed: boolean;
    critical_tasks: string[];
    tool_slices: { tool: string; min_pass_rate: string }[];
    max_rollout_p95_ms?: number;
    min_group_confidence?: string;
    cost_plan?: { run_id: string; revision: number; digest: string };
    max_cost_per_pass_usd?: string;
}

/** A saved set of frozen final-test rules. */
export interface EvaluationPolicy {
    id: string;
    name: string;
    environment_id: string;
    created_at?: string;
    run_id?: string | null;
    comparison: BenchmarkSpec & { models: string[] };
    criteria?: EvaluationCriteria;
    [key: string]: unknown;
}

/** A development cost plan that final-test criteria can freeze. */
export interface PolicyCostPlan {
    run_id: string;
    revision: number;
    digest: string;
    spec: { models: { endpoint: string }[] };
}

/** `GET /v1/environments/{id}/evaluation-policies`. */
export interface EvaluationPolicies {
    test_used: boolean;
    policies: EvaluationPolicy[];
    truncated?: boolean;
    cost_plans: PolicyCostPlan[];
    task_set: { tasks: { id: string; group: string; tools: string[] }[] };
    tasks: { id: string; label: string }[];
}

/** One criterion checked against a final-test result. */
export interface EvaluationCheck {
    key: string;
    actual: unknown;
    limit: unknown;
    state: string;
}

/** A comparison report's assessment against its frozen rules. */
export interface WorkflowEvaluation {
    state: string;
    name?: string;
    policy?: { id: string };
    evidence_kind?: string;
    exploratory?: boolean;
    independence_ref?: string;
    rows?: { endpoint: string; state: string; checks: EvaluationCheck[] }[];
}

export type CostUnit = "setup" | "monthly" | "per_task";

export interface CostModelSpec {
    endpoint: string;
    inference_billing: "request_charges" | "included_in_hosting" | string;
    price_date: string | null;
    reference: string;
    [key: string]: unknown;
}

export interface CostPlanSpec {
    monthly_tasks_low: number;
    monthly_tasks_expected: number;
    monthly_tasks_peak: number;
    amortization_months: number;
    models: CostModelSpec[];
    [key: string]: unknown;
}

export interface CostScenario {
    name: "low" | "expected" | "peak";
    monthly_attempts: number;
    monthly_usd: string | number | null;
    entered_monthly_subtotal_usd: string | number | null;
    usd_per_passing_task: string | number | null;
}

/** `GET /v1/environments/reports/{id}/cost-plan`. Planning estimates only. */
export interface CostPlan {
    basis: {
        run_id: string;
        digest: string;
        active: boolean;
        evidence_kind?: string;
        partition?: string;
        models: {
            endpoint: string;
            passed: number;
            measured_trials: number;
            independent_tasks: number;
            inference_per_task_usd: string | number | null;
        }[];
    };
    revision: number;
    stale: boolean;
    record: unknown;
    fields: { key: string; label: string; unit: CostUnit }[];
    spec: CostPlanSpec;
    projection: {
        rows: {
            endpoint: string;
            inference_billing: string;
            no_passing_trials: boolean;
            missing: string[];
            scenarios: CostScenario[];
        }[];
        [key: string]: unknown;
    };
}
