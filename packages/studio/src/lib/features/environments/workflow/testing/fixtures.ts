import type { EnvironmentPreview } from "../../types.ts";
import type {
    CostPlan,
    EvaluationPolicies,
    WorkflowActivity,
    WorkflowCollection,
    WorkflowEnvironment,
} from "../types.ts";

export const collection = <T>(): WorkflowCollection<T> => ({
    items: [],
    errors: [],
    truncated: false,
    unreadable_records: false,
});

export function activity(): WorkflowActivity {
    return {
        source_eligibility: {
            usable: true,
            state: "independent",
            reason: "Independent",
        },
        comparisons: collection(),
        drafts: collection(),
        plans: collection(),
        compute: { cluster_configured: false },
        checked_at: "2026-01-02T03:04:05Z",
    };
}

export function environment(id: string): WorkflowEnvironment {
    return {
        id,
        spec: { name: id, source_ref: "source" },
        policy: {
            approved_by: "reviewer",
            rights_ref: "approval",
            principals: ["operator"],
            allowed_uses: ["training", "evaluation"],
        },
        counts: { train: 2, dev: 1, test: 1 },
        group_counts: { train: 2, dev: 1, test: 1 },
        tool_names: [],
        metric: "exact_match",
        files: { "train.sft.jsonl": "a".repeat(64) },
        boundary: "Recorded only",
        evidence_kind: "synthetic",
    };
}

export function policies(): EvaluationPolicies {
    return {
        test_used: false,
        policies: [],
        cost_plans: [],
        task_set: {
            tasks: [
                { id: "task1", group: "group1", tools: ["erp.lookup"] },
                { id: "task2", group: "group2", tools: ["code.read"] },
            ],
        },
        tasks: [
            { id: "task1", label: "Order review" },
            { id: "task2", label: "Code review" },
        ],
    };
}

export function preview(): EnvironmentPreview {
    return {
        id: "environment",
        started: false,
        runId: "",
        needsReview: false,
        plan: {
            environment_id: "environment",
            spec: { split: "test", models: ["baseline"], max_cases: 2 },
            approval_digest: "approved",
        },
    };
}

export function criteriaValues() {
    return {
        name: "final-test",
        min_pass_rate: 90,
        min_independent_groups: 2,
        independence_ref: "Reviewed",
        independence_reviewed: true,
        critical_tasks: ["task1"],
    };
}

export function costPlan(): CostPlan {
    return {
        basis: {
            run_id: "run-id",
            digest: "basis-digest",
            active: false,
            evidence_kind: "synthetic",
            partition: "dev",
            models: [
                {
                    endpoint: "baseline",
                    passed: 1,
                    measured_trials: 2,
                    independent_tasks: 2,
                    inference_per_task_usd: "0.01",
                },
            ],
        },
        revision: 0,
        stale: false,
        record: null,
        fields: [{ key: "training_usd", label: "Training", unit: "setup" }],
        spec: {
            monthly_tasks_low: 100,
            monthly_tasks_expected: 1000,
            monthly_tasks_peak: 10000,
            amortization_months: 12,
            models: [
                {
                    endpoint: "baseline",
                    training_usd: null,
                    inference_billing: "request_charges",
                    reference: "",
                    price_date: null,
                },
            ],
        },
        projection: {
            rows: [
                {
                    endpoint: "baseline",
                    inference_billing: "request_charges",
                    no_passing_trials: false,
                    missing: ["training_usd"],
                    scenarios: [
                        {
                            name: "expected",
                            monthly_attempts: 1000,
                            monthly_usd: null,
                            entered_monthly_subtotal_usd: null,
                            usd_per_passing_task: null,
                        },
                    ],
                },
            ],
        },
    };
}
