import { expect, it } from "vitest";
import {
    pairedCostNote,
    pairedMetricRow,
    pairedPath,
    pairedResultValue,
    pairedUnavailable,
} from "./paired.ts";
import { paired } from "./testing/fixtures.ts";

it("test_unknowns_small_groups_and_escaping_are_explicit", () => {
    const f = paired();
    const [rate, cost] = f.rows?.[0].metrics ?? [];
    expect(pairedMetricRow(rate)).toEqual({
        label: "Pass rate",
        values: "50.0% → 100.0%",
        change: "+50.0 pp",
        range: "Unavailable",
        note: "More groups needed",
    });
    expect(pairedMetricRow(cost)).toMatchObject({
        values: "Unknown → Unknown",
        change: "Unknown",
    });
    expect(JSON.stringify(pairedMetricRow(cost))).not.toMatch(/NaN|\$0/);

    rate.interval = { low: -0.1, high: 0.6 };
    rate.reason = "interval_crosses_zero";
    expect(pairedMetricRow(rate)).toMatchObject({
        range: "-10.0 pp to +60.0 pp",
        note: "Difference unclear",
    });
    expect(pairedCostNote(f)).toEqual({
        review: true,
        text: "Add a cost plan to compare total estimated cost.",
    });
    f.cost_assumptions = { state: "stale" };
    expect(pairedCostNote(f).text).toMatch(/needs review/);
    f.cost_assumptions = {
        state: "current",
        kind: "plan",
        revision: 3,
        monthly_tasks: 1200,
    };
    expect(pairedCostNote(f)).toEqual({
        review: false,
        text: "Cost: plan version 3 · 1,200 tasks / month",
    });
    f.state = "unavailable";
    f.reason = "source_unavailable";
    expect(pairedUnavailable(f)).toMatch(/approval changed/);
    f.reason = "__proto__";
    expect(pairedUnavailable(f)).toBe("Comparison unavailable.");
    expect(pairedResultValue("cost_per_pass_usd", 0)).toBe("$0");
    expect(pairedResultValue("cost_per_pass_usd", -0.5, true)).toBe("−$0.5");
    expect(pairedResultValue("rollout_p95_ms", 12.34, true)).toBe("+12.3 ms");
});

it("reads saved results with an optional baseline", () => {
    expect(pairedPath("run-id")).toBe(
        "/v1/environments/reports/run-id/paired-comparison",
    );
    expect(pairedPath("run-id", "candidate")).toBe(
        "/v1/environments/reports/run-id/paired-comparison?baseline=candidate",
    );
});
