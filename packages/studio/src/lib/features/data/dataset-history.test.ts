import { expect, it } from "vitest";
import {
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
    expect(validMetrics(metrics, counts, 4)).toBe(false);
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
