import { expect, it } from "vitest";
import {
    savedCosts,
    sortedScores,
    validMetrics,
    type DatasetRun,
    type DatasetScore,
    type ScoreOrder,
} from "./dataset-history.ts";

function run(id: string, change: Partial<DatasetScore> = {}): DatasetRun {
    return {
        id,
        created_at: "2026-12-18T00:00:00Z",
        status: "completed",
        comparison_group: "same",
        split: "test",
        split_size: 2,
        unique_tasks: 2,
        metric: "exact_match",
        grader: "v1",
        repetitions: 1,
        original_prompt_only: false,
        rows: [
            {
                endpoint: "model",
                model: null,
                revision: null,
                complete: true,
                planned_cases: 2,
                completed_cases: 2,
                passed: 1,
                pass_rate: 0.5,
                p50_ms: 4,
                p95_ms: 8,
                tokens: 12,
                recorded_usd: "0.30",
                usd_per_correct: "0.30",
                estimated_tokens_usd: null,
                warmup_trials: 0,
                request_failures: 0,
                ...change,
            },
        ],
    };
}

it("sorts measurements within one set without treating missing or estimated charges as free", () => {
    const scores = [
        run("unknown", {
            usd_per_correct: null,
            recorded_usd: null,
            estimated_tokens_usd: "0.01",
        }),
        run("base"),
        run("free", {
            usd_per_correct: "0",
            recorded_usd: "0",
            pass_rate: 1,
            passed: 2,
            tokens: 32,
            p50_ms: 3,
            p95_ms: 9,
        }),
        run("partial", { complete: false, tokens: 1, p50_ms: 0 }),
    ];
    const ids = (order: ScoreOrder) =>
        sortedScores(scores, order).map((s) => s.run.id);
    for (const key of [
        "pass_rate",
        "recorded_usd",
        "usd_per_correct",
        "p50_ms",
    ] as const)
        expect(ids(key)[0]).toBe("free");
    expect(ids("recorded_usd")).toEqual(["free", "base", "unknown", "partial"]);
    expect(ids("p95_ms")).toEqual(["unknown", "base", "free", "partial"]);
    expect(ids("tokens")).toEqual(["unknown", "base", "free", "partial"]);
    expect(ids("saved")).toEqual(["unknown", "base", "free", "partial"]);
    for (const comparison_group of [null, "different"]) {
        const mixed = [run("base"), { ...scores[2], comparison_group }];
        expect(sortedScores(mixed, "pass_rate")[0].run.id).toBe("base");
    }
});

it("ranks scored requests separately, preserving unknown charges and zero passes", () => {
    const split = {
        warmup_trials: 1,
        warmup_usd: "0.29",
        measured_usd: "0.01",
        measured_usd_per_correct: "0.01",
    };
    const runs = [
        run("legacy", { warmup_trials: 1, estimated_tokens_usd: "0.001" }),
        run("no warm-ups", { recorded_usd: "0.05", usd_per_correct: "0.05" }),
        run("scored", split),
        run("invalid", { ...split, warmup_usd: "0.27" }),
        run("partial", { ...split, complete: false }),
        run("unpriced warm-up", {
            ...split,
            warmup_usd: null,
            recorded_usd: null,
            usd_per_correct: null,
        }),
        run("missed", {
            ...split,
            passed: 0,
            pass_rate: 0,
            measured_usd_per_correct: null,
            usd_per_correct: null,
        }),
    ];
    const rows = sortedScores(runs, "usd_per_correct", "measured");
    expect(rows.map(({ run }) => run.id)).toEqual([
        "scored",
        "unpriced warm-up",
        "no warm-ups",
        "legacy",
        "invalid",
        "partial",
        "missed",
    ]);
    expect(rows[6].costs).toEqual({
        recorded_usd: "0.01",
        usd_per_correct: null,
    });
    for (const index of [3, 4, 5])
        expect(rows[index].costs.recorded_usd).toBeNull();
    expect(sortedScores(runs, "usd_per_correct")[0].run.id).toBe("no warm-ups");
    const tiny = run("tiny", {
        ...split,
        recorded_usd: "0.000001",
        warmup_usd: "0",
        measured_usd: "0.000001",
        passed: 2,
        measured_usd_per_correct: "0.000000500000",
    });
    expect(savedCosts(tiny.rows[0], "measured").usd_per_correct).toBe(
        "0.000000500000",
    );
});

it("rejects partial and reversed differences, while allowing null measurements and fractional cents", () => {
    const unavailable = { baseline: null, candidate: null, delta: null };
    const metrics = {
        pass_rate: { baseline: 1 / 3, candidate: 1, delta: 2 / 3 },
        tokens: { baseline: 10, candidate: 12, delta: 2 },
        p50_ms: unavailable,
        p95_ms: unavailable,
        recorded_usd: {
            baseline: "0.10",
            candidate: "0.099999",
            delta: "-0.000001",
        },
        usd_per_correct: {
            baseline: "0.10",
            candidate: "0.033333",
            delta: "-0.066667",
        },
    };
    const counts = { fixed: 2, regressed: 0, both_passed: 1, both_missed: 0 };
    expect(validMetrics(metrics, counts, 3)).toBe(true);
    const split = {
        ...metrics,
        warmup_usd: {
            baseline: "0.01",
            candidate: "0.009999",
            delta: "-0.000001",
        },
        measured_usd: { baseline: "0.09", candidate: "0.09", delta: "0" },
        measured_usd_per_correct: {
            baseline: "0.09",
            candidate: "0.03",
            delta: "-0.06",
        },
    };
    expect(validMetrics(split, counts, 3)).toBe(true);
    for (const change of [
        { warmup_usd: undefined },
        { warmup_usd: split.measured_usd },
        { measured_usd_per_correct: split.measured_usd },
    ])
        expect(validMetrics({ ...split, ...change }, counts, 3)).toBe(false);
    expect(validMetrics(metrics, counts, 4)).toBe(false);
    expect(validMetrics(metrics, { ...counts, both_missed: 1 }, 3)).toBe(false);
    expect(
        validMetrics(
            metrics,
            { fixed: 3, regressed: 1, both_passed: 0, both_missed: -1 },
            3,
        ),
    ).toBe(false);
    expect(
        validMetrics({ ...metrics, recorded_usd: unavailable }, counts, 3),
    ).toBe(false);
    expect(
        validMetrics(
            {
                ...metrics,
                usd_per_correct: {
                    baseline: "0.10",
                    candidate: "0.009",
                    delta: "-0.091",
                },
            },
            counts,
            3,
        ),
    ).toBe(false);
    expect(
        validMetrics(
            { ...metrics, tokens: { ...metrics.tokens, delta: -2 } },
            counts,
            3,
        ),
    ).toBe(false);
    expect(
        validMetrics(
            { ...metrics, recorded_usd: { ...unavailable, delta: "0" } },
            counts,
            3,
        ),
    ).toBe(false);
    expect(
        validMetrics(
            { ...metrics, p95_ms: { ...unavailable, candidate: NaN } },
            counts,
            3,
        ),
    ).toBe(false);
    const malformed = JSON.parse(
        JSON.stringify({ ...metrics, tokens: undefined }),
    );
    expect(validMetrics(malformed, counts, 3)).toBe(false);
});
