import type { Studio } from "#lib/state/studio.svelte.ts";
import type { PairedComparison, PairedMetric } from "./types.ts";

/** A paired measure, or its change when `difference` is set. Never NaN. */
export function pairedResultValue(
    key: string,
    value: unknown,
    difference = false,
): string {
    if (
        value === null ||
        value === undefined ||
        !Number.isFinite(Number(value))
    )
        return "Unknown";
    const n = Number(value);
    const sign = difference && n > 0 ? "+" : "";
    if (key === "pass_rate")
        return `${sign}${(n * 100).toFixed(1)}${difference ? " pp" : "%"}`;
    if (key === "rollout_p95_ms")
        return `${sign}${n.toLocaleString(undefined, { maximumFractionDigits: 1 })} ms`;
    return `${sign}${n < 0 ? "−" : ""}$${Math.abs(n).toLocaleString(undefined, { maximumSignificantDigits: 5 })}`;
}

const unavailable: Record<string, string> = {
    source_unavailable: "The source is unavailable or its approval changed.",
    incomplete_comparison:
        "Finish the comparison and verify every planned trial first.",
    evidence_unavailable: "The saved evidence could not be verified.",
    unpaired_trials: "The saved trials do not form matching pairs.",
};

const own = (table: Record<string, string>, key: unknown) =>
    typeof key === "string" && Object.hasOwn(table, key) ? table[key] : "";

/** Why no paired analysis is shown. */
export function pairedUnavailable(data: PairedComparison): string {
    return own(unavailable, data.reason) || "Comparison unavailable.";
}

const labels: Record<string, string> = {
    pass_rate: "Pass rate",
    rollout_p95_ms: "Recorded rollout p95",
    cost_per_pass_usd: "Estimated cost / pass",
};

const reasons: Record<string, string> = {
    missing_costs_or_no_passes: "Review costs and passing trials",
    missing_timings: "Timing missing",
    too_few_groups: "More groups needed",
    undefined_resamples: "Some samples undefined",
    insufficient_variation: "Too little variation",
    interval_crosses_zero: "Difference unclear",
};

export interface PairedMetricRow {
    label: string;
    /** "baseline → candidate". */
    values: string;
    change: string;
    range: string;
    note: string;
}

export function pairedMetricRow(metric: PairedMetric): PairedMetricRow {
    return {
        label: own(labels, metric.key) || metric.key,
        values: `${pairedResultValue(metric.key, metric.baseline)} → ${pairedResultValue(metric.key, metric.candidate)}`,
        change: pairedResultValue(metric.key, metric.difference, true),
        range: metric.interval
            ? `${pairedResultValue(metric.key, metric.interval.low, true)} to ${pairedResultValue(metric.key, metric.interval.high, true)}`
            : "Unavailable",
        note:
            own(reasons, metric.reason) ||
            (metric.direction === "higher"
                ? "Higher in this analysis"
                : metric.direction === "lower"
                  ? "Lower in this analysis"
                  : "Difference unclear"),
    };
}

/** The cost line under the paired results; `review` asks for the cost plan. */
export function pairedCostNote(data: PairedComparison): {
    text: string;
    review: boolean;
} {
    const cost = data.cost_assumptions ?? {};
    if (cost.state !== "current")
        return {
            review: true,
            text:
                cost.state === "stale"
                    ? "The cost plan needs review after evidence changed."
                    : "Add a cost plan to compare total estimated cost.",
        };
    return {
        review: false,
        text: `Cost: ${cost.kind === "frozen_evaluation_rules" ? "frozen evaluation assumptions" : `plan version ${cost.revision}`} · ${Number(cost.monthly_tasks).toLocaleString()} tasks / month`,
    };
}

/** The saved-results path for a run, with an optional baseline model. */
export function pairedPath(runId: string, baseline = ""): string {
    return `/v1/environments/reports/${encodeURIComponent(runId)}/paired-comparison${baseline ? `?baseline=${encodeURIComponent(baseline)}` : ""}`;
}

/** Reads a run's paired analysis. Reading never submits model work. */
export function loadPaired(
    studio: Studio,
    runId: string,
    baseline = "",
): Promise<PairedComparison> {
    return studio.api<PairedComparison>(pairedPath(runId, baseline));
}
