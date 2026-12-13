import type { InferenceEndpoint } from "#lib/features/inference/types.ts";
import type { EnvironmentPreview } from "../../types.ts";
import type {
    ComparisonEnvironment,
    ComparisonPlan,
    ComparisonReport,
    ComparisonWorker,
    PairedComparison,
    RequestEvidence,
} from "../types.ts";

/** The run ID the report fixtures use. */
export const runId = "run-a";

/** A registered endpoint. `provider` "openai" or "anthropic" points at the public API. */
export function endpoint(
    name: string,
    config: Record<string, unknown> = {},
    extra: Record<string, unknown> = {},
): InferenceEndpoint {
    const provider = config.provider as string | undefined;
    return {
        config: {
            name,
            model: "fixture",
            base_url:
                provider === "openai"
                    ? "https://api.openai.com/v1"
                    : provider === "anthropic"
                      ? "https://api.anthropic.com/v1"
                      : "http://localhost",
            data_policy_ref: "synthetic",
            ...config,
        },
        ...extra,
    };
}

export function environment(
    id: string,
    name = id,
    usable = true,
): ComparisonEnvironment {
    return {
        id,
        name,
        counts: { dev: 3, test: 4 },
        evidence_kind: "synthetic",
        source_eligibility: { usable },
    };
}

export const acceptingWorker = (): ComparisonWorker => ({
    running: true,
    accepting: true,
    active: 0,
    queued: 0,
    max_active: 4,
    available_slots: 4,
    checked_at: "2026-12-10T01:00:00Z",
});

/** A ready preview plan for one model on the development tasks. */
export function plan(overrides: Partial<ComparisonPlan> = {}): ComparisonPlan {
    return {
        environment_id: "env",
        spec: {
            models: ["baseline"],
            split: "dev",
            protocol: "json_actions",
            max_cases: 3,
            max_requests: 24,
        },
        budgets: { approved: { reserved_usd: "0.5", available_usd: "10" } },
        blockers: [],
        issues: [],
        worker: acceptingWorker(),
        unique_tasks_per_model: 3,
        cases_per_model: 3,
        measured_cases_per_model: 3,
        maximum_model_requests: 24,
        evidence_kind: "synthetic",
        approval_digest: "approved",
        ...overrides,
    };
}

export function preview(
    overrides: Partial<EnvironmentPreview> = {},
): EnvironmentPreview {
    return {
        id: "env",
        plan: plan(),
        runId,
        started: false,
        needsReview: false,
        ...overrides,
    };
}

/** A saved report in `state` with `responses` received. */
export function report(
    state = "running",
    responses = 0,
    overrides: Partial<ComparisonReport> = {},
): ComparisonReport {
    return {
        id: runId,
        status: state,
        execution: { state },
        plan: plan({
            spec: { models: ["baseline", "candidate"], split: "dev" },
        }),
        summary: [
            {
                model: "baseline",
                passed: 1,
                coverage_gaps: 0,
                completed_cases: 1,
                planned_cases: 3,
            },
        ],
        cases: [],
        responses_received: responses,
        request_accounting: {
            pending: 0,
            reserved_attempts: 1,
            unknown: 0,
            failed: 0,
            not_reserved: 0,
        },
        request_evidence: [],
        request_costs: null,
        evidence_checked_at: "2026-12-10T01:00:00Z",
        meaning: "Recorded-path benchmark on synthetic tasks.",
        ...overrides,
    };
}

export function requestEntry(
    overrides: Partial<RequestEvidence> = {},
): RequestEvidence {
    return {
        id: "r",
        endpoint: "<img>",
        task_id: "<bad>",
        step: 2,
        status: "blocked",
        ledger_recorded: false,
        review_budget: "approved",
        budget: null,
        ...overrides,
    };
}

export function paired(): PairedComparison {
    return {
        run_id: "run-id",
        baseline: "baseline",
        models: ["baseline", "candidate"],
        state: "analysed",
        groups: 2,
        trials_per_model: 4,
        evidence_kind: "synthetic",
        checked_at: "2026-12-10",
        method: { minimum_groups: 20 },
        cost_assumptions: { state: "missing" },
        rows: [
            {
                candidate: "<img onerror=bad>",
                metrics: [
                    {
                        key: "pass_rate",
                        baseline: 0.5,
                        candidate: 1,
                        difference: 0.5,
                        interval: null,
                        reason: "too_few_groups",
                        direction: "inconclusive",
                    },
                    {
                        key: "cost_per_pass_usd",
                        baseline: null,
                        candidate: null,
                        difference: null,
                        interval: null,
                        reason: "missing_costs_or_no_passes",
                        direction: "inconclusive",
                    },
                ],
            },
        ],
    };
}
