import { expect, it } from "vitest";
import {
    costHint,
    limitSummary,
    sorted,
    label,
    display,
    sessionHint,
    type Row,
} from "./replay.ts";

it("sorts dollars numerically, retaining failures at the end", () => {
    const a = [
        { model: "qwen3-14b", cost_per_million: 0.09, margin: -1 },
        { model: "qwen3-4b", cost_per_million: null, margin: null },
        { model: "qwen3-8b", cost_per_million: 0.015, margin: 0.7 },
    ] as Row[];
    expect(sorted(a, "cost_per_million", true)).toEqual([a[2], a[0], a[1]]);
    expect(sorted(a, "cost_per_million", false)).toEqual([a[0], a[2], a[1]]);
    expect(sorted(a, "model", true)).toEqual([a[1], a[2], a[0]]);
    expect(display(a[0], "margin")).toBe("-100%");
    expect(display(a[1], "margin")).toBe("—");
    expect(display(a[2], "margin")).toBe("70%");
    expect(label("luciole-23b")).toBe("Luciole 23B");
    expect(label("qwen3-8b-refit")).toBe("Qwen3 8B refit");
    expect(label("luciole-23b-refit")).toBe("Luciole 23B refit");
    expect(label("rush-384")).toContain("384");
});

it("rounds minimum service time up and distinguishes an impossible rate", () => {
    expect(sessionHint(138.256)).toContain("2 min 19 s");
    expect(sessionHint(0.7)).toContain("1 s");
    expect(sessionHint(59.1)).toContain("1 min per start");
    expect(sessionHint(null)).toContain("misses");
    expect(sessionHint(0)).toContain("no startup cost");
});

it("distinguishes excessive busy cost from gaps between requests", () => {
    const row = {
        busy_cost_ratio: 3.026,
        limits_missed: ["margin", "task_accuracy"],
    } as Row;
    expect(limitSummary(row)).toBe("margin, task accuracy");
    expect(costHint(row)).toContain("3.03×");
    expect(costHint({ ...row, busy_cost_ratio: 0.8 })).toContain(
        "Waiting and startup",
    );
    expect(costHint({ ...row, busy_cost_ratio: null })).toContain(
        "No billable",
    );
});
