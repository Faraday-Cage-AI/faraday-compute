import type {
    DecisionPolicy,
    EvaluationReport,
    LoadTest,
    LoadTestResult,
    Scorecard,
} from "../types.ts";

/** A saved paired comparison of two models, the second blocked by its gate. */
export function evaluationReport(
    overrides: Partial<EvaluationReport> = {},
): EvaluationReport {
    return {
        id: "f00d000001cc",
        capability_id: "cab0000001bb",
        created_at: "2026-12-03T10:00:00+00:00",
        evidence_kind: "customer",
        transport: "http",
        gate_passed: false,
        activation_eligible: false,
        thresholds: { min_score: 0.85 },
        coverage: { gate_reasons: ["coverage_ok"] },
        targets: {
            frontier: {
                model: "gpt-x",
                baseline: { score: 0.8 },
                with_lessons: {
                    score: 0.9,
                    errors: 1,
                    latency_ms: { p95: 420 },
                    tokens: { prompt: 100, completion: 50 },
                },
                score_gain: 0.1,
                gate_passed: true,
                gate_reasons: [],
            },
            private: {
                model: "qwen",
                baseline: { score: 0.7 },
                with_lessons: {
                    score: 0.65,
                    errors: 0,
                    latency_ms: { p95: 200 },
                    tokens: { prompt: 10, completion: 5 },
                },
                score_gain: -0.05,
                gate_passed: false,
                gate_reasons: ["score_below_minimum", "regression"],
            },
        },
        ...overrides,
    };
}

/** Cost assumptions for the models of `evaluationReport()`. */
export function policy(
    overrides: Partial<DecisionPolicy> = {},
): DecisionPolicy {
    return {
        id: "p0110000001a",
        content: {
            name: "support-costs",
            models: [
                { target: "frontier", model: "gpt-x" },
                { target: "private", model: "qwen" },
            ],
        },
        ...overrides,
    };
}

export function scorecard(overrides: Partial<Scorecard> = {}): Scorecard {
    return {
        id: "5c0e000001dd",
        content: {
            name: "support-scorecard",
            transport: "http",
            evidence_kind: "customer",
            monthly_tasks: 10000,
            price_date: "2026-12-01",
            recommendation: {
                action: "keep_frontier",
                reasons: ["private_below_threshold", "cost_unknown"],
            },
            rows: [
                {
                    target: "frontier",
                    arm: "baseline",
                    score: 0.9,
                    confidence_interval_95: [0.8, 0.95],
                    latency_ms: { p95: 300 },
                    cost: { usd_per_success: 0.0123 },
                    criteria_passed: true,
                },
                {
                    target: "private",
                    arm: "with_lessons",
                    score: 0.6,
                    confidence_interval_95: [0.5, 0.7],
                    latency_ms: { p95: 120 },
                    cost: { usd_per_success: null },
                    criteria_passed: false,
                },
            ],
        },
        ...overrides,
    };
}

export function loadTest(overrides: Partial<LoadTest> = {}): LoadTest {
    return {
        id: "10ad000001ee",
        created_at: "2026-12-04T10:00:00+00:00",
        status: "incomplete",
        transport: "fixture",
        evidence_kind: "customer",
        targets: 2,
        concurrency: 4,
        settled: 7,
        planned: 12,
        ...overrides,
    };
}

export function loadTestResult(
    overrides: Partial<LoadTestResult> = {},
): LoadTestResult {
    return {
        id: "10ad000001ee",
        status: "incomplete",
        transport: "http",
        plan: {
            evidence_kind: "customer",
            requests_planned: 12,
            load: { concurrency: 4, repetitions: 3 },
        },
        summary: {
            completed: 7,
            pending: 2,
            usage_complete: false,
            reported_tokens: { prompt: 0, completion: 0 },
        },
        measured: { unique_cases: 3 },
        batches: [
            {
                phase: "measured",
                target: "frontier",
                arm: "with_lessons",
                repetition: 1,
                case_ids: ["a", "b", "c"],
                complete: false,
                completed_per_second: 1.25,
                summary: {
                    completed: 2,
                    passed: 2,
                    errors: 0,
                    latency_ms: { p95: 210 },
                },
            },
            {
                phase: "warmup",
                target: "frontier",
                arm: "baseline",
                repetition: 0,
                case_ids: ["w"],
                complete: true,
                completed_per_second: 3,
                summary: {
                    completed: 1,
                    passed: 1,
                    errors: 0,
                    latency_ms: { p95: 90 },
                },
            },
        ],
        ...overrides,
    };
}
