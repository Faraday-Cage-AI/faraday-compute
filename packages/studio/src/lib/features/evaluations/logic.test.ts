import { expect, it } from "vitest";
import type { Plan } from "#lib/features/plans/types.ts";
import {
    batchRow,
    matchingPolicies,
    minimumScore,
    originLabel,
    percent,
    planOptions,
    points,
    policyBody,
    policyCommand,
    releaseCheckQuery,
    reportTargets,
    scorecardRow,
} from "./logic.ts";
import { evaluationReport, policy } from "./testing/fixtures.ts";

it("formats scores and changes", () => {
    expect(percent(0.925)).toBe("92.5%");
    expect(points(0.04)).toBe("+4.0 pp");
    expect(points(-0.1)).toBe("-10.0 pp");
    expect(originLabel("fixture", "customer")).toBe("Simulated");
    expect(originLabel("http", "customer")).toBe("customer");
});

it("summarises each report target", () => {
    const report = evaluationReport();
    expect(reportTargets(report)).toEqual([
        {
            name: "frontier",
            model: "gpt-x",
            baseline: "80.0%",
            withLessons: "90.0%",
            change: "+10.0 pp",
            passed: true,
            reasons: "All configured gates passed.",
            summary: "With lessons: 1 errors · p95 420 ms · 150 tokens",
        },
        expect.objectContaining({
            name: "private",
            change: "-5.0 pp",
            passed: false,
            reasons: "score_below_minimum, regression",
        }),
    ]);
    expect(minimumScore(report)).toBe("85%");
    expect(minimumScore({})).toBe("—");
});

it("offers only assumptions for the same models", () => {
    const report = evaluationReport();
    const same = policy();
    const other = policy({
        id: "p2",
        content: {
            name: "other",
            models: [{ target: "frontier", model: "gpt-x" }],
        },
    });
    const wrongModel = policy({
        id: "p3",
        content: {
            name: "wrong",
            models: [
                { target: "frontier", model: "gpt-y" },
                { target: "private", model: "qwen" },
            ],
        },
    });
    expect(matchingPolicies([same, other, wrongModel], report)).toEqual([same]);
});

it("groups each model's fields and leaves out the confirmation", () => {
    expect(
        policyBody(
            {
                name: "support",
                monthly_tasks: 100,
                "m0.target": "a",
                "m0.input_usd_per_million": 2,
                "m1.target": "b",
                "m1.gpu_count": 1,
                confirmed: true,
            },
            2,
        ),
    ).toEqual({
        name: "support",
        monthly_tasks: 100,
        models: [
            { target: "a", input_usd_per_million: 2 },
            { target: "b", gpu_count: 1 },
        ],
        assumptions_reviewed: true,
    });
});

it("names plans and leaves an empty baseline out of the release query", () => {
    const plan = {
        id: "0123456789abcdef",
        spec: { kind: "model", name: "chat" },
    } as Plan;
    expect(planOptions([plan])).toEqual([
        { value: "0123456789abcdef", label: "chat · 0123456789" },
    ]);
    expect(
        releaseCheckQuery({
            model_id: "m",
            evaluation_id: "e",
            baseline_id: "",
        }),
    ).toBe("model_id=m&evaluation_id=e");
    expect(
        releaseCheckQuery({
            model_id: "m",
            evaluation_id: "e",
            baseline_id: "b",
        }),
    ).toBe("model_id=m&evaluation_id=e&baseline_id=b");
});

it("shows partial batches and unknown measurements", () => {
    expect(
        batchRow({
            target: "frontier",
            arm: "with_lessons",
            repetition: 2,
            case_ids: ["a", "b", "c"],
            complete: false,
            completed_per_second: null,
            summary: {
                completed: 2,
                passed: 1,
                errors: 1,
                latency_ms: { p95: 12.345 },
            },
        }),
    ).toEqual({
        target: "frontier",
        arm: "with lessons",
        repetition: "2",
        requests: "2 / 3 · partial",
        outcomes: "1 / 1",
        accuracy: "Unknown",
        passedRate: "Unknown",
        p50: "Unknown",
        p95: "12.3",
        throughput: "Unknown",
    });
});

it("counts errors as misses and uses the measured pass rate", () => {
    const batch = {
        case_ids: ["a", "b", "c"],
        complete: true,
        accepted_per_second: 2.43,
        completed_per_second: 3.68,
        summary: {
            completed: 3,
            passed: 2,
            errors: 1,
            latency_ms: { p50: 105.76, p95: 212 },
        },
    };
    expect(batchRow(batch)).toMatchObject({
        accuracy: "66.7%",
        passedRate: "2.4",
        throughput: "3.7",
        p50: "105.8",
        p95: "212.0",
    });
    for (const summary of [
        { completed: 2, passed: 2 },
        { completed: 3 },
        { completed: 3, passed: 4 },
    ]) {
        expect(batchRow({ ...batch, summary })).toMatchObject({
            accuracy: "Unknown",
            passedRate: "Unknown",
        });
    }
    expect(
        batchRow({
            ...batch,
            summary: { completed: 3, passed: 0 },
            accepted_per_second: 0,
        }),
    ).toMatchObject({ accuracy: "0.0%", passedRate: "0.0" });
});

it("shows scorecard rows with an unknown cost", () => {
    expect(
        scorecardRow({
            target: "frontier",
            arm: "baseline",
            score: 0.9,
            confidence_interval_95: [0.8, 0.95],
            latency_ms: { p95: 300 },
            cost: { usd_per_success: null },
            criteria_passed: false,
        }),
    ).toEqual({
        target: "frontier",
        arm: "Baseline",
        score: "90.0%",
        interval: "80.0–95.0%",
        p95: "300 ms",
        cost: "Unknown",
        passed: false,
    });
    expect(
        scorecardRow({ arm: "with_lessons", cost: { usd_per_success: 0.01 } }),
    ).toMatchObject({ arm: "With lessons", cost: "$0.0100" });
});

it("binds the policy ID in both CLI commands", () => {
    const command = policyCommand("po1icy");
    expect(command.match(/--decision-policy po1icy/g)).toHaveLength(2);
    expect(command).toContain("--dry-run");
});
