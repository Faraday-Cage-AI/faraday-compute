import { expect, it } from "vitest";
import {
    axes,
    comparisonPrompt,
    costLabel,
    difference,
    marginTarget,
    discountedMargin,
    validPoint,
    type Row,
    type Limits,
} from "./comparison.ts";

const row = {
    run_id: "deadbeef-0000-4000-8000-000000000001",
    path: "Generation",
    accuracy_pct: 85,
    p95_ms: 100,
    warm_usd_per_1000_correct: 0.003,
    model: "private-canary",
} as Row;
const second = {
    ...row,
    run_id: "deadbeef-0000-4000-8000-000000000002",
    p95_ms: 4000,
    warm_usd_per_1000_correct: 0.009,
};

it("plots the actual values, including equal and zero latency", () => {
    const scale = axes([row, second], false);
    expect(scale.log).toBe(true);
    expect(scale.x(row.p95_ms)).toBe(0);
    expect(scale.x(second.p95_ms)).toBe(1);
    expect(scale.x(scale.tick(0.5))).toBeCloseTo(0.5);
    const zero = axes([{ ...row, p95_ms: 0, accuracy_pct: 0 }], false);
    expect(zero.log).toBe(false);
    expect(zero.x(0)).toBe(0);
    expect(zero.y(0)).toBe(1);
    const cost = axes([row, second], true);
    expect(cost.x(0.003)).toBeCloseTo(1 / 3);
    expect(cost.y(85)).toBe(0.5);
});

it("keeps missing prices and zero denominators out of relative comparisons", () => {
    expect(validPoint({ ...row, warm_usd_per_1000_correct: null })).toBe(true);
    expect(validPoint({ ...row, warm_usd_per_1000_correct: 0 })).toBe(false);
    expect(validPoint({ ...row, p95_ms: NaN })).toBe(false);
    expect(validPoint({ ...row, accuracy_pct: 101 })).toBe(false);
    expect(costLabel(null)).toBe("Unavailable");
    expect(costLabel(0.00000027)).toContain("27");
    expect(difference(88, 83)).toBe("+5 pp");
    expect(difference(55, 100, true)).toBe("−45%");
    expect(difference(55, 0, true)).toBeNull();
    expect(difference(null, 10, true)).toBeNull();
    expect(difference(50, 50)).toBe("Equal");
});

it("computes a serving price for a 70 percent margin and half the comparison price", () => {
    const target = marginTarget(0.003, 0.003)!;
    expect(target.price).toBeCloseTo(0.02);
    expect(target.reference).toBeCloseTo(0.04);
    expect(marginTarget(null, 0)).toBeNull();
    expect(marginTarget(1, NaN)).toBeNull();
    expect(marginTarget(1, -1)).toBeNull();
});

it("copies a read-only selection and filters without row text or credentials", () => {
    const limits: Limits = {
        rank_by: "cost",
        minimum_accuracy_pct: 82,
        maximum_p95_ms: 550,
    };
    const stamp = "a".repeat(64);
    const prompt = (
        workspace = "home",
        run = row,
        criteria = limits,
        study = stamp,
    ) =>
        comparisonPrompt(
            "https://studio.example",
            workspace,
            "demo",
            study,
            criteria,
            [run, second],
        );
    const value = prompt()!;
    expect(value).toContain("Read-only");
    expect(value).toContain('"expected_tenant":"demo"');
    expect(value).toContain("compare_inference_runs " + JSON.stringify(limits));
    expect(value).toContain(stamp);
    expect(value).toContain(second.run_id);
    expect(value).not.toMatch(/canary|token|https:/i);
    expect(prompt("home", { ...row, run_id: "bad" })).toBeNull();
    expect(prompt("home", { ...row, path: "untrusted" })).toBeNull();
    expect(prompt("home", row, limits, "wrong")).toBeNull();
    expect(
        prompt("home", row, { ...limits, minimum_accuracy_pct: 102 }),
    ).toBeNull();
    expect(prompt("ws-aabbcc0011223344")).toBeNull();
});

it("compares all serving costs with half the reference price on equal units", () => {
    const balanced = discountedMargin(0.003, 0.003, 0.04)!;
    expect(balanced.pct).toBeCloseTo(70);
    expect(balanced.remaining).toBe(0);
    expect(balanced.price).toBeCloseTo(0.02);
    expect(discountedMargin(0.003, 0.004, 0.04)!.remaining).toBeCloseTo(-0.001);
    expect(discountedMargin(0.003, 0, 0.04)!.remaining).toBeCloseTo(0.003);
    expect(discountedMargin(0.03, 0, 0.04)!.pct).toBeCloseTo(-50);
    expect(discountedMargin(null, 0, 0.04)).toBeNull();
    expect(discountedMargin(0.1, -1, 0.5)).toBeNull();
    for (const price of [0, -2, undefined, Infinity, NaN, Number.MIN_VALUE])
        expect(discountedMargin(0.1, 0, price)).toBeNull();
});
