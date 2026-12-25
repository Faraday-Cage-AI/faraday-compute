import { RunUpdates } from "./run-updates.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { ManagedRun } from "./types.ts";

// Numeric observations from the saved run journal. No telemetry and no model dispatch.

/** The metrics Studio charts, with their labels, in the order the select offers them. */
export const trainingMetricLabels: Readonly<Record<string, string>> = {
    loss: "Loss",
    reward: "Reward",
    reward_std: "Reward spread",
    frac_reward_zero_std: "Fraction of groups with equal rewards",
    grad_norm: "Gradient norm",
    learning_rate: "Learning rate",
    entropy: "Entropy",
    kl: "KL divergence",
    "rewards/chosen": "Chosen reward",
    "rewards/rejected": "Rejected reward",
    "rewards/accuracies": "Preference accuracy",
    "rewards/margins": "Reward margin",
};

/** One completed optimizer logging interval. */
export interface TrainingMetricPoint {
    step: number;
    elapsed_seconds?: number;
    values: Record<string, unknown>;
}

export interface TrainingMetricSnapshot {
    steps: number;
    max_steps: number;
    observed_at?: string;
    /** How many reported values were not finite numbers and were left out. */
    omitted_values?: number;
    points: TrainingMetricPoint[];
}

/** What `GET /v1/managed-runs/{id}/metrics` returns. */
export interface TrainingMetrics {
    run_id: string;
    run_revision: number;
    state: "reported" | "unavailable" | "not_reported";
    phase?: string;
    snapshot?: TrainingMetricSnapshot | null;
    [key: string]: unknown;
}

/** A finite number to five significant digits, else "Unknown". */
export function metricNumber(value: unknown): string {
    return typeof value === "number" && Number.isFinite(value)
        ? Number(value.toPrecision(5)).toString()
        : "Unknown";
}

/** A point with a finite value of `key`, which `TrainingMetricPoint` guarantees. */
export type MetricPoint = TrainingMetricPoint & {
    values: Record<string, number>;
};

/** The points with a positive whole step and a finite value of `key`. */
export function trainingMetricPoints(
    snapshot: TrainingMetricSnapshot | null | undefined,
    key: string,
): MetricPoint[] {
    return (snapshot?.points ?? []).filter(
        (p): p is MetricPoint =>
            Number.isInteger(p?.step) &&
            p.step > 0 &&
            typeof p.values?.[key] === "number" &&
            Number.isFinite(p.values[key]),
    );
}

/** The charted metrics that have at least one value, in label order. */
export function trainingMetricKeys(
    snapshot: TrainingMetricSnapshot | null | undefined,
): string[] {
    return Object.keys(trainingMetricLabels).filter(
        (key) => trainingMetricPoints(snapshot, key).length > 0,
    );
}

/** A chart's coordinates in its `0 0 width 196` view box. */
export interface MetricChart {
    width: number;
    /** The x coordinate where the plot ends. */
    right: number;
    /** Three horizontal grid lines with their value labels, low to high. */
    ticks: { y: number; label: string }[];
    /** The SVG `points` of the line. */
    line: string;
    dots: { x: number; y: number; title: string }[];
    maxStep: number;
    label: string;
}

/**
 * The chart of `key`'s points, with the x axis from step 0 to the last step. A flat
 * series gets a small band around its value. Small and large values tick in
 * exponential notation.
 */
export function trainingMetricChart(
    points: readonly MetricPoint[],
    key: string,
    width = 640,
): MetricChart | null {
    if (!points.length) return null;
    const values = points.map((p) => p.values[key]);
    const first = Math.min(...values);
    const last = Math.max(...values);
    const pad =
        first === last
            ? Math.max(Math.abs(first) * 0.1, 0.01)
            : (last - first) * 0.08;
    const low = first - pad;
    const high = last + pad;
    const maxStep = Math.max(1, ...points.map((p) => p.step));
    const right = width - 28;
    const x = (step: number) => 58 + (step / maxStep) * (right - 58);
    const y = (value: number) => 16 + ((high - value) / (high - low)) * 140;
    const tick = (v: number) =>
        v && (Math.abs(v) < 0.01 || Math.abs(v) >= 10000)
            ? v.toExponential(1)
            : Number(v.toPrecision(4)).toString();
    return {
        width,
        right,
        ticks: [low, (low + high) / 2, high].map((v) => ({
            y: y(v),
            label: tick(v),
        })),
        line: points
            .map(
                (p) => `${x(p.step).toFixed(2)},${y(p.values[key]).toFixed(2)}`,
            )
            .join(" "),
        dots: points.map((p) => ({
            x: x(p.step),
            y: y(p.values[key]),
            title: `Step ${p.step}: ${metricNumber(p.values[key])}`,
        })),
        maxStep,
        label: `${trainingMetricLabels[key] ?? key}, ${points.length} recorded observations`,
    };
}

/** The metrics of one open run, as its detail view keeps them. */
export interface ManagedMetricsView {
    id: string;
    /** The selected metric. */
    metric: string;
    pending: boolean;
    data: TrainingMetrics | null;
    /** The run's metrics digest `data` was read for. */
    digest: string | null;
    /** Independent of run status, so a chart outage never stops status checks. */
    updates: RunUpdates;
    paused: boolean;
    /** The last read failed. The last saved observations stay shown. */
    error: boolean;
}

export function newManagedMetricsView(id: string): ManagedMetricsView {
    return {
        id,
        metric: "loss",
        pending: false,
        data: null,
        digest: null,
        updates: new RunUpdates(),
        paused: false,
        error: false,
    };
}

const states = new Set(["reported", "unavailable", "not_reported"]);

/** The response, when it is for `run` at its revision or later. Throws otherwise. */
export function validateTrainingMetrics(
    data: unknown,
    run: Pick<ManagedRun, "id" | "revision">,
): TrainingMetrics {
    const d = data as Partial<TrainingMetrics> | null;
    if (
        !d ||
        d.run_id !== run.id ||
        !Number.isInteger(d.run_revision) ||
        (d.run_revision as number) < (run.revision ?? 0) ||
        !states.has(d.state as string)
    )
        throw new Error("Metrics response is incomplete");
    return d as TrainingMetrics;
}

/**
 * Reads the run's metrics again unless they are loading or unchanged since the last
 * read, as the run's metrics digest tells. A failed read keeps the last observations and
 * sets `error`. A reply is dropped when `current()` turned false meanwhile.
 */
export async function refreshManagedMetrics(
    studio: Studio,
    view: ManagedMetricsView,
    run: Pick<ManagedRun, "id" | "revision" | "progress">,
    current: () => boolean,
): Promise<void> {
    const digest = run.progress?.training_metrics?.digest || "none";
    if (
        !current() ||
        view.pending ||
        view.paused ||
        view.updates.remaining ||
        (view.data && view.digest === digest)
    )
        return;
    view.pending = true;
    try {
        const data = await studio.api(
            `/v1/managed-runs/${encodeURIComponent(view.id)}/metrics`,
        );
        if (!current()) return;
        view.data = validateTrainingMetrics(data, run);
        view.digest = digest;
        view.error = false;
        view.updates.reset();
    } catch (error) {
        if (current()) {
            view.paused = view.updates.interrupted(error) === null;
            view.error = true;
            view.digest = null;
        }
    } finally {
        view.pending = false;
    }
}

/** The notice above the metrics after a failed or unavailable read, else empty. */
export function managedMetricsWarning(view: ManagedMetricsView): string {
    if (view.error)
        return view.data?.snapshot
            ? "Updates interrupted. Showing the last saved observations."
            : "Could not load training metrics.";
    return view.data?.state === "unavailable"
        ? "Metrics unavailable. Showing any previously saved observations."
        : "";
}

/** Saves the loaded metrics as "<id>-training-metrics.json". Sends no request. */
export function downloadManagedMetrics(
    studio: Studio,
    view: ManagedMetricsView,
): void {
    if (!view.data?.snapshot) return;
    studio.saveJson(view.data, `${view.id}-training-metrics.json`);
}
