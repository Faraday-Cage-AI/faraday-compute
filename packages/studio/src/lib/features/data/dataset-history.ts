import { measurementCost } from "../environments/comparisons/measurements.ts";

const phaseKeys = [
    "warmup_usd",
    "measured_usd",
    "measured_usd_per_correct",
] as const;
type PhaseKey = (typeof phaseKeys)[number];

export type CostBasis = "all" | "measured";

export interface DatasetScore extends Partial<Record<PhaseKey, string | null>> {
    endpoint: string;
    model: string | null;
    revision: string | null;
    planned_cases: number;
    completed_cases: number;
    passed: number;
    complete: boolean;
    pass_rate: number | null;
    p50_ms: number | null;
    p95_ms: number | null;
    requests_per_minute?: number | null;
    tokens: number | null;
    recorded_usd: string | null;
    usd_per_correct: string | null;
    estimated_tokens_usd: string | null;
    warmup_trials: number;
    request_failures: number;
}

export interface DatasetRun {
    id: string;
    created_at: string;
    status: string;
    comparison_group: string | null;
    split: "dev" | "test";
    split_size: number;
    unique_tasks: number | null;
    repetitions: number;
    metric: string;
    grader: string | null;
    original_prompt_only: boolean;
    rows: DatasetScore[];
}

export interface DatasetPage {
    dataset_id: string;
    items: DatasetRun[];
    next_offset: number | null;
    model_requests_made: 0;
}

/** Preserve both the base and the adapter when showing a combined revision. */
export function displayRevision(revision: string) {
    const parts = revision.split("+");
    if (
        parts.length > 2 ||
        !parts.every((part) => /^[a-f0-9]{32,64}$/i.test(part))
    )
        return revision;
    return parts.map((part) => part.slice(0, 8)).join(" + ");
}

export function groupedScores(runs: DatasetRun[]) {
    const groups = new Map<string, DatasetRun[]>();
    for (const run of runs) {
        const key = run.comparison_group ?? "legacy-" + run.id;
        const group = groups.get(key);
        if (group) group.push(run);
        else groups.set(key, [run]);
    }
    return Array.from(groups.values());
}

export function milliseconds(value: number | null) {
    if (value == null) return "Unknown";
    return (
        value.toLocaleString(undefined, {
            maximumFractionDigits: value < 0.1 ? 3 : 1,
        }) + " ms"
    );
}

type Change<T> = { baseline: T | null; candidate: T | null; delta: T | null };

export type MatchedMetrics = {
    pass_rate: Change<number>;
    p50_ms: Change<number>;
    p95_ms: Change<number>;
    tokens: Change<number>;
    recorded_usd: Change<string>;
    usd_per_correct: Change<string>;
} & Partial<Record<PhaseKey, Change<string>>>;

// Check both the invoice split and the denominator. An unpriced warm-up can
// coexist with a fully recorded set of scored requests (and vice versa).
function validSplit(
    total: string | null,
    warmup: string | null | undefined,
    measured: string | null | undefined,
    unit: string | null | undefined,
    passed: number,
) {
    for (const value of [total, warmup, measured, unit]) {
        if (value === null) continue;
        if (
            typeof value !== "string" ||
            !/^\d+(\.\d{1,12})?$/.test(value) ||
            !Number.isFinite(Number(value))
        )
            return false;
    }
    if (measured != null && warmup != null) {
        if (
            total == null ||
            Math.abs(Number(total) - Number(measured) - Number(warmup)) >
                4 * Number.EPSILON * Number(total)
        )
            return false;
    } else if (total != null && (warmup != null || measured != null))
        return false;
    if (measured == null || !passed) return unit === null;
    const expected = Number(measured) / passed;
    return (
        unit != null &&
        Math.abs(expected - Number(unit)) <= 5e-13 + Number.EPSILON * expected
    );
}

export function savedCosts(row: DatasetScore, basis: CostBasis) {
    if (basis === "all" || row.warmup_trials === 0) {
        return {
            recorded_usd: row.recorded_usd,
            usd_per_correct: row.usd_per_correct,
        };
    }
    if (
        !row.complete ||
        !validSplit(
            row.recorded_usd,
            row.warmup_usd,
            row.measured_usd,
            row.measured_usd_per_correct,
            row.passed,
        )
    )
        return { recorded_usd: null, usd_per_correct: null };
    return {
        recorded_usd: row.measured_usd,
        usd_per_correct: row.measured_usd_per_correct,
    };
}

// A stored comparison may come from an older operator. If it supplies
// measurements, verify the shape and direction before showing a saving.
export function validMetrics(
    metrics: MatchedMetrics,
    counts: Record<
        "both_passed" | "fixed" | "regressed" | "both_missed",
        number
    >,
    trials: number,
) {
    if (
        !metrics?.pass_rate ||
        !Number.isSafeInteger(trials) ||
        trials <= 0 ||
        !counts ||
        ![
            counts.fixed,
            counts.regressed,
            counts.both_passed,
            counts.both_missed,
        ].every((value) => Number.isSafeInteger(value) && value >= 0) ||
        counts.fixed +
            counts.regressed +
            counts.both_passed +
            counts.both_missed !==
            trials ||
        metrics.pass_rate.baseline !==
            (counts.both_passed + counts.regressed) / trials ||
        metrics.pass_rate.candidate !==
            (counts.both_passed + counts.fixed) / trials
    )
        return false;
    const split = phaseKeys.some((key) => metrics[key] !== undefined);
    for (const name of split ? [...metricKeys, ...phaseKeys] : metricKeys) {
        const pair = metrics[name];
        if (!pair) return false;
        const { baseline, candidate, delta } = pair;
        const currency = name.includes("usd");
        for (const value of [baseline, candidate, delta]) {
            if (value === null) continue;
            if (
                currency
                    ? typeof value !== "string" ||
                      !/^-?\d+(\.\d+)?$/.test(value)
                    : typeof value !== "number"
            )
                return false;
            if (!Number.isFinite(Number(value))) return false;
        }
        if (Number(baseline) < 0 || Number(candidate) < 0) return false;
        if (baseline === null || candidate === null) {
            if (delta !== null) return false;
            continue;
        }
        const a = Number(baseline),
            b = Number(candidate);
        if (
            delta === null ||
            Math.abs(b - a - Number(delta)) >
                4 * Number.EPSILON * Math.max(a, b)
        )
            return false;
    }
    for (const side of ["baseline", "candidate"] as const) {
        const total = metrics.recorded_usd[side];
        const unit = metrics.usd_per_correct[side];
        const passed =
            counts.both_passed +
            (side === "baseline" ? counts.regressed : counts.fixed);
        if (total === null || passed === 0) {
            if (unit !== null) return false;
        } else {
            const expected = Number(total) / passed;
            if (
                unit === null ||
                Math.abs(Number(unit) - expected) >
                    5e-13 + Number.EPSILON * expected
            )
                return false;
        }
    }
    if (!split) return true;
    return (["baseline", "candidate"] as const).every((side) =>
        validSplit(
            metrics.recorded_usd[side],
            metrics.warmup_usd?.[side],
            metrics.measured_usd?.[side],
            metrics.measured_usd_per_correct?.[side],
            counts.both_passed +
                (side === "baseline" ? counts.regressed : counts.fixed),
        ),
    );
}

const metricKeys = [
    "pass_rate",
    "p50_ms",
    "p95_ms",
    "tokens",
    "recorded_usd",
    "usd_per_correct",
] as const;

export const scoreOrders = {
    saved: "Newest runs",
    pass_rate: "Highest accuracy",
    usd_per_correct: "Lowest cost per correct",
    p50_ms: "Lowest p50 latency",
    p95_ms: "Lowest p95 latency",
    recorded_usd: "Lowest charge",
    tokens: "Fewest tokens",
} as const;
export type ScoreOrder = keyof typeof scoreOrders;

export function comparableScores(group: DatasetRun[]) {
    const key = group[0]?.comparison_group;
    return (
        !!key &&
        group.every((run) => run.comparison_group === key) &&
        group.reduce((n, run) => n + run.rows.length, 0) > 1
    );
}

// Flatten only inside one verified task set. Keep the original run next to
// its endpoint so reordering never changes the links or the selected pair.
export function sortedScores(
    group: DatasetRun[],
    order: ScoreOrder,
    basis: CostBasis = "all",
) {
    const scores = group.flatMap((run) =>
        run.rows.map((row) => ({ run, row, costs: savedCosts(row, basis) })),
    );
    if (order === "saved" || !comparableScores(group)) return scores;
    const rank = ({ row, costs }: (typeof scores)[number]) => {
        if (!row.complete) return Infinity;
        const value =
            order === "recorded_usd" || order === "usd_per_correct"
                ? costs[order]
                : row[order];
        if (value == null || value === "" || !Number.isFinite(Number(value)))
            return Infinity;
        return order === "pass_rate" ? -Number(value) : Number(value);
    };
    return scores.sort((a, b) => {
        const left = rank(a),
            right = rank(b);
        return left === right ? 0 : left - right;
    });
}

export function formatMetric(
    key: keyof MatchedMetrics,
    value: number | string | null,
    change = false,
) {
    if (value == null || value === "" || !Number.isFinite(Number(value)))
        return "—";
    const raw = Number(value);
    if (change && raw === 0) return "Same";
    const prefix = !change ? "" : raw < 0 ? "−" : "+";
    const n = Math.abs(raw);
    switch (key) {
        case "pass_rate":
            return (
                prefix +
                (n > 0 && n < 0.0001
                    ? "<0.01"
                    : (n * 100).toLocaleString(undefined, {
                          maximumFractionDigits: 2,
                      })) +
                (change ? " pp" : "%")
            );
        case "tokens":
            return prefix + n.toLocaleString();
        case "p50_ms":
        case "p95_ms":
            return prefix + milliseconds(n);
        default:
            return prefix + measurementCost(n);
    }
}
