import { expect, it } from "vitest";
import { comparisonMeasurements, measurementCost } from "./measurements.ts";
import type { ComparisonReport, MetricRow } from "./types.ts";

const text = (report: ComparisonReport) =>
    JSON.stringify(comparisonMeasurements(report));

it("test_result_table_distinguishes_partial_unreviewed_and_measured_evidence", () => {
    const row: MetricRow = {
        model: '<img onerror="bad">',
        complete: false,
        passed: 1,
        planned_cases: 2,
        completed_cases: 1,
        coverage_gaps: 0,
        pass_rate: null,
        rollout_ms: { complete: false, p50: null, p95: null },
        model_cost: {
            complete: false,
            usd_per_passed_task: null,
            held_usd: "0.1",
            recorded_charges_usd: "0.02",
        },
    };
    const report: ComparisonReport = {
        comparison_metrics: { attribution_known: true, rows: [row] },
    };
    let html = text(report);
    expect(html).toMatch(/Incomplete run/);
    expect(html).not.toMatch(/NaN/);
    expect(html).not.toMatch(/0 ms/);

    row.complete = true;
    html = text(report);
    expect(html).toMatch(/Review charges/);
    expect(html).toMatch(/Not measured/);
    row.rollout_ms = { complete: true, p50: 12, p95: 30 };
    row.pass_rate = 0.5;
    row.model_cost = {
        ...row.model_cost,
        complete: true,
        usd_per_passed_task: "0.020000",
    };
    html = text(report);
    expect(html).toMatch(/12 ms/);
    expect(html).toMatch(/30 ms/);
    expect(html).toMatch(/50.0%/);
    expect(html).toMatch(/\$0.02/);

    row.token_estimate = { complete: true, usd_per_passed_task: "0.000235" };
    expect(text(report)).toMatch(/\$0.000235/);
    row.token_estimate.complete = false;
    expect(text(report)).not.toMatch(/\$0.000235/);

    report.comparison_metrics = {
        ...report.comparison_metrics,
        attribution_known: false,
    };
    row.model_cost.recorded_charges_usd = null;
    html = text(report);
    expect(html).toMatch(/Check request records/);
    expect(html).toMatch(/Recorded Unknown/);

    report.comparison_metrics.attribution_known = true;
    row.passed = 0;
    expect(text(report)).toMatch(/No passing tasks/);

    report.plan = {
        spec: { repetitions: 2, concurrency: 2, warmup_cases: 1 },
        unique_tasks_per_model: 2,
        cases_per_model: 5,
        measured_cases_per_model: 4,
    };
    row.throughput = { complete: true, trials_per_second: 1.25 };
    const load = comparisonMeasurements(report);
    expect(load).toMatchObject({ kind: "metrics", load: true });
    html = JSON.stringify(load);
    expect(html).toMatch(/1.25/);
    expect(html).toMatch(/2 independent tasks/);
    expect(html).toMatch(/1 warm-up \/ model/);

    row.complete = false;
    row.throughput.complete = false;
    html = text(report);
    expect(html).not.toMatch(/1.25/);
    expect(html).toMatch(/Incomplete run/);

    row.request_failures = 1;
    row.completed_cases = 1;
    row.passed = 0;
    html = text(report);
    expect(html).toMatch(/1 request\(s\) blocked or failed/);
    expect(html).toMatch(/Not measured/);
    expect(html).not.toMatch(/0.0%/);

    expect(comparisonMeasurements({ summary: [] })).toEqual({
        kind: "summary",
        rows: [],
    });
});

it("never rounds a small cost to zero and says when it is unknown", () => {
    expect(measurementCost(null)).toBe("Unknown");
    expect(measurementCost("0.0000001")).toBe("$0.0000001");
    expect(measurementCost("0.000000500000")).toBe("$0.0000005");
    expect(measurementCost("0.000000250000")).toBe("$0.00000025");
    expect(measurementCost("0.000001250000")).toBe("$0.00000125");
    expect(measurementCost("0.000000000001")).toBe("$0.000000000001");
    expect(measurementCost("0.0000000000001")).toBe("< $0.000000000001");
    expect(measurementCost("")).toBe("Unknown");
    expect(measurementCost(NaN)).toBe("Unknown");
    expect(measurementCost(0)).toBe("$0");
});

it("offers the baseline comparison only for a saved run of two or more models", () => {
    const rows = [{ model: "a" }, { model: "b" }];
    expect(
        comparisonMeasurements({ id: "run", comparison_metrics: { rows } }),
    ).toMatchObject({ paired: true });
    expect(
        comparisonMeasurements({ comparison_metrics: { rows } }),
    ).toMatchObject({ paired: false });
    expect(
        comparisonMeasurements({
            id: "run",
            comparison_metrics: { rows: rows.slice(1) },
        }),
    ).toMatchObject({ paired: false });
});
