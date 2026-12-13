import type { BenchmarkPlan, EnvironmentReport } from "../types.ts";
import type { EvaluationPolicy, WorkflowEvaluation } from "./types.ts";

/** The frozen rules a comparison preview applies, if any. */
export function previewRule(
    plan: BenchmarkPlan,
): Pick<EvaluationPolicy, "id" | "name" | "criteria"> | null {
    return (plan.evaluation_policy ?? null) as Pick<
        EvaluationPolicy,
        "id" | "name" | "criteria"
    > | null;
}

/** The frozen pass rate and group count, as the preview summarizes them. */
export function ruleThresholds(
    rule: Pick<EvaluationPolicy, "criteria">,
): string {
    const rate = Number(rule.criteria?.min_pass_rate) * 100;
    return `Minimum pass rate ${rate}% · ${rule.criteria?.min_independent_groups} independent groups`;
}

/** A report's assessment against its frozen rules, if it has rules. */
export function reportEvaluation(
    report: EnvironmentReport,
): WorkflowEvaluation | null {
    return (report.evaluation ?? null) as WorkflowEvaluation | null;
}

const criterionLabels: Record<string, string> = {
    pass_rate: "Pass rate",
    independent_groups: "Independent groups",
    group_confidence_lower: "Group pass-rate lower bound (95%)",
    critical_tasks: "Failed critical trials",
    recorded_rollout_p95_ms: "Recorded rollout p95",
    full_cost_per_pass_usd: "Estimated cost per passing task",
};

export function criterionLabel(key: string): string {
    return criterionLabels[key] || key.replace(/^tool:/, "Tool: ");
}

/** A measured value or threshold: rates as percentages, dollars and milliseconds. */
export function criterionValue(key: string, value: unknown): string {
    if (value === null || value === undefined) return "Unknown";
    if (
        key === "pass_rate" ||
        key === "group_confidence_lower" ||
        key.startsWith("tool:")
    )
        return (Number(value) * 100).toFixed(1) + "%";
    if (key.endsWith("_usd"))
        return (
            "$" +
            Number(value).toLocaleString(undefined, {
                maximumFractionDigits: 8,
            })
        );
    return String(value) + (key.endsWith("_ms") ? " ms" : "");
}

const rowStates: Record<string, string> = {
    passed: "Criteria met",
    failed: "Criteria not met",
    incomplete: "Incomplete",
};

export function evaluationRowState(state: string): string {
    return rowStates[state] || "Incomplete";
}
