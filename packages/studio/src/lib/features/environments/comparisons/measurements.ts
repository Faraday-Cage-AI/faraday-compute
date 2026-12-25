import { environmentLoadTest } from "./messages.ts";
import type {
    ComparisonReport,
    ComparisonSummary,
    MetricRow,
} from "./types.ts";

// Dividing a six-place ledger charge across successful trials can require
// twelve decimal places. Keep the same resolution as the saved comparison.
const dollars = new Intl.NumberFormat(undefined, { maximumFractionDigits: 12 });

export function measurementCost(value: unknown): string {
    if (
        (typeof value !== "string" && typeof value !== "number") ||
        (typeof value === "string" && !value.trim())
    )
        return "Unknown";
    const n = Number(value);
    if (!Number.isFinite(n) || n < 0) return "Unknown";
    if (n > 0 && n < 1e-12) return "< $0.000000000001";
    return "$" + dollars.format(n);
}

function timing(row: MetricRow, percentile: "p50" | "p95"): string {
    if (row.rollout_ms?.complete)
        return `${Number(row.rollout_ms[percentile]).toLocaleString(undefined, { maximumFractionDigits: 1 })} ms`;
    return row.complete ? "Not measured" : "Incomplete";
}

function price(row: MetricRow, attributionKnown: boolean): string {
    if (!row.complete) return "Incomplete run";
    if (!attributionKnown) return "Check request records";
    if (!row.model_cost?.complete) return "Review charges";
    if (!row.passed) return "No passing tasks";
    return measurementCost(row.model_cost.usd_per_passed_task);
}

function estimate(row: MetricRow): string {
    if (!row.complete) return "Incomplete run";
    if (!row.token_estimate?.complete) return "Unknown";
    if (!row.passed) return "No passing tasks";
    return measurementCost(row.token_estimate.usd_per_passed_task);
}

function throughput(row: MetricRow): string {
    if (row.throughput?.complete)
        return Number(row.throughput.trials_per_second).toLocaleString(
            undefined,
            { maximumFractionDigits: 3 },
        );
    return row.complete ? "Not measured" : "Incomplete";
}

/** One model's row of the "Compare results" table, as text. */
export interface MeasurementRow {
    model: string;
    /** Under the model name: failures, "Complete" or progress. */
    state: string;
    passed: string;
    /** The pass rate, such as "50.0%", or "". */
    rate: string;
    /** Actions outside the recorded path, or "". */
    gaps: string;
    p50: string;
    p95: string;
    throughput: string;
    estimate: string;
    price: string;
    recorded: string;
}

export type ComparisonMeasurements =
    | { kind: "summary"; rows: ComparisonSummary[] }
    | {
          kind: "metrics";
          load: boolean;
          /** Independent tasks, repeats, concurrency and warm-up, for load tests. */
          loadNote: string;
          rows: MeasurementRow[];
          /** Whether "Compare with baseline" applies: two or more models and a saved run. */
          paired: boolean;
      };

/** The result table of a report: per-model metrics, or the older pass summary. */
export function comparisonMeasurements(
    report: ComparisonReport,
): ComparisonMeasurements {
    const metrics = report.comparison_metrics;
    if (!metrics?.rows) return { kind: "summary", rows: report.summary ?? [] };
    const plan = report.plan;
    const load = environmentLoadTest(plan?.spec);
    const known = Boolean(metrics.attribution_known);
    return {
        kind: "metrics",
        load,
        loadNote: load
            ? `${plan?.unique_tasks_per_model} independent tasks · ${plan?.spec?.repetitions} repeats · ${plan?.spec?.concurrency} concurrent · ${(plan?.cases_per_model ?? 0) - (plan?.measured_cases_per_model ?? 0)} warm-up / model`
            : "",
        paired: metrics.rows.length > 1 && Boolean(report.id),
        rows: metrics.rows.map((row) => ({
            model: row.model,
            state: row.request_failures
                ? `${row.request_failures} request(s) blocked or failed`
                : row.complete
                  ? "Complete"
                  : `${row.completed_cases} / ${row.planned_cases} finished`,
            passed:
                row.request_failures &&
                row.completed_cases === row.request_failures
                    ? "Not measured"
                    : `${row.passed} / ${row.planned_cases}`,
            rate:
                row.pass_rate == null ||
                (row.request_failures &&
                    row.completed_cases === row.request_failures)
                    ? ""
                    : `${(row.pass_rate * 100).toFixed(1)}%`,
            gaps: row.coverage_gaps
                ? `${row.coverage_gaps} outside recorded path`
                : "",
            p50: timing(row, "p50"),
            p95: timing(row, "p95"),
            throughput: throughput(row),
            estimate: estimate(row),
            price: price(row, known),
            recorded: `Recorded ${measurementCost(row.model_cost?.recorded_charges_usd)} · held ${measurementCost(row.model_cost?.held_usd)}`,
        })),
    };
}
