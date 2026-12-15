import { labelStatus, short } from "#lib/format/index.ts";
import type { FieldValues } from "#lib/forms/index.ts";
import type { Plan } from "#lib/features/plans/types.ts";
import type {
    DecisionPolicy,
    EvaluationReport,
    LoadBatch,
    ScorecardRow,
} from "./types.ts";

const text = (value: unknown) =>
    value === undefined || value === null ? "" : String(value);

/** A 0–1 score as a percentage with one decimal, such as "92.5%". */
export function percent(value: unknown): string {
    return `${(Number(value ?? 0) * 100).toFixed(1)}%`;
}

/** A score change in percentage points, signed, such as "+4.0 pp". */
export function points(value: unknown): string {
    const n = Number(value ?? 0);
    return `${n >= 0 ? "+" : ""}${(n * 100).toFixed(1)} pp`;
}

/** "Simulated" for fixture runs, otherwise `fallback`. */
export function originLabel(transport: unknown, fallback: unknown): string {
    return transport === "fixture" ? "Simulated" : text(fallback);
}

/** Each compared model: scores with and without the lessons, the change and its gate. */
export function reportTargets(report: EvaluationReport) {
    return Object.entries(report.targets ?? {}).map(([name, t]) => {
        const lessons = t.with_lessons ?? {};
        const tokens = lessons.tokens ?? {};
        return {
            name,
            model: text(t.model),
            baseline: percent(t.baseline?.score),
            withLessons: percent(lessons.score),
            change: points(t.score_gain),
            passed: Boolean(t.gate_passed),
            reasons: t.gate_reasons?.length
                ? t.gate_reasons.join(", ")
                : "All configured gates passed.",
            summary: `With lessons: ${text(lessons.errors) || 0} errors · p95 ${text(lessons.latency_ms?.p95)} ms · ${Number(tokens.prompt ?? 0) + Number(tokens.completion ?? 0)} tokens`,
        };
    });
}

/** The minimum score as a percentage, as the report recorded it. */
export function minimumScore(report: EvaluationReport): string {
    const min = report.thresholds?.min_score;
    return min === undefined ? "—" : `${min * 100}%`;
}

/** Saved cost assumptions whose models match the report's targets one to one. */
export function matchingPolicies(
    policies: readonly DecisionPolicy[],
    report: EvaluationReport,
): DecisionPolicy[] {
    const targets = report.targets ?? {};
    return policies.filter((p) => {
        const models = p.content?.models ?? [];
        return (
            models.length === Object.keys(targets).length &&
            models.every((m) => targets[text(m.target)]?.model === m.model)
        );
    });
}

/**
 * The policy request from the assumptions form: shared settings at the top, each
 * model's `m<i>.` fields as one entry of `models`, and the review as
 * `assumptions_reviewed`.
 */
export function policyBody(values: FieldValues, modelCount: number) {
    const models = Array.from({ length: modelCount }, (_, i) => {
        const prefix = `m${i}.`;
        return Object.fromEntries(
            Object.entries(values)
                .filter(([key]) => key.startsWith(prefix))
                .map(([key, value]) => [key.slice(prefix.length), value]),
        );
    });
    const body = Object.fromEntries(
        Object.entries(values).filter(
            ([key]) => !/^m\d+\./.test(key) && key !== "confirmed",
        ),
    );
    return { ...body, models, assumptions_reviewed: values.confirmed };
}

/** A plan as a release check option: its name and short ID. */
export function planOptions(plans: readonly Plan[]) {
    return plans.map((p) => ({
        value: p.id,
        label: `${p.spec.name} · ${short(p.id)}`,
    }));
}

/** Release check query parameters, without an empty baseline. */
export function releaseCheckQuery(values: Record<string, unknown>): string {
    const params = new URLSearchParams();
    for (const key of ["model_id", "evaluation_id", "baseline_id"])
        if (values[key]) params.set(key, text(values[key]));
    return params.toString();
}

/** A number with one decimal, or "Unknown". */
export function measured(value: unknown): string {
    return value === undefined || value === null
        ? "Unknown"
        : Number(value).toFixed(1);
}

/** What one load test batch row shows. */
export function batchRow(batch: LoadBatch) {
    const s = batch.summary ?? {};
    const count = batch.case_ids?.length ?? 0;
    // An interrupted batch can finish only the easiest requests.
    const accuracy =
        batch.complete === true &&
        count > 0 &&
        s.completed === count &&
        typeof s.passed === "number" &&
        Number.isInteger(s.passed) &&
        s.passed >= 0 &&
        s.passed <= count &&
        (s.errors === undefined ||
            (Number.isInteger(s.errors) &&
                s.errors >= 0 &&
                s.passed + s.errors <= count))
            ? s.passed / count
            : null;
    return {
        target: text(batch.target),
        arm: labelStatus(batch.arm),
        repetition: text(batch.repetition),
        requests: `${text(s.completed) || 0} / ${(batch.case_ids ?? []).length}${batch.complete ? "" : " · partial"}`,
        outcomes: `${text(s.passed) || 0} / ${text(s.errors) || 0}`,
        accuracy: accuracy === null ? "Unknown" : percent(accuracy),
        passedRate:
            accuracy === null ? "Unknown" : measured(batch.accepted_per_second),
        p50: measured(s.latency_ms?.p50),
        p95: measured(s.latency_ms?.p95),
        throughput: measured(batch.completed_per_second),
    };
}

/** What one scorecard row shows. */
export function scorecardRow(row: ScorecardRow) {
    const usd = row.cost?.usd_per_success;
    return {
        target: text(row.target),
        arm: row.arm === "baseline" ? "Baseline" : "With lessons",
        score: percent(row.score),
        interval: `${(row.confidence_interval_95 ?? [])
            .map((v) => (Number(v) * 100).toFixed(1))
            .join("–")}%`,
        p95: `${text(row.latency_ms?.p95)} ms`,
        cost:
            usd === null || usd === undefined
                ? "Unknown"
                : `$${Number(usd).toFixed(4)}`,
        passed: Boolean(row.criteria_passed),
    };
}

/** The CLI load test workflow. */
export const benchmarkCommand =
    "uv run faraday learn benchmark CAPABILITY_ID \\\n  suite.yaml targets.json --concurrency 2 --repetitions 3 \\\n  --max-requests 200 --dry-run\n\n# Review the preview, then use its plan_digest\nuv run faraday learn benchmark CAPABILITY_ID \\\n  suite.yaml targets.json --concurrency 2 --repetitions 3 \\\n  --max-requests 200 --approved-plan PLAN_DIGEST\n\n# Ctrl-C stops new requests and saves partial results.\nuv run faraday learn load-report RUN_ID";

/** The CLI commands that bind saved cost assumptions to a comparison. */
export function policyCommand(id: string): string {
    return `faraday learn compare LESSON_SET suite.yaml targets.json \\\n  --decision-policy ${id} --dry-run --max-requests 200\n\n# Review the preview before approving its digest.\nfaraday learn compare LESSON_SET suite.yaml targets.json \\\n  --decision-policy ${id} --max-requests 200 --approved-plan PLAN_DIGEST`;
}
