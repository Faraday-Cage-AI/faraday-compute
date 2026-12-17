import { expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import type { Row } from "./comparison.ts";
import RunChart from "./run-chart.svelte";
import type { Study } from "./efficiency.ts";
import Shortlist from "./shortlist.svelte";

function item(n: number, cost: number | null): Row {
    return {
        model: "model-" + n,
        run_id: "deadbeef-0000-4000-8000-00000000000" + n,
        path: "Generation",
        source: "aws",
        device: "A10G",
        mode: "prefix",
        bits: 4,
        width: 32,
        calibrated: false,
        field_kernel: null,
        document_layers: null,
        classifier_layers: null,
        total_layers: null,
        repeats: 1,
        attempts: 100,
        correct: 90 - n,
        accuracy_pct: 90 - n,
        p95_ms: 170 + n,
        warm_usd_per_1000_correct: cost,
    };
}
async function show(rows: Row[]) {
    const select = vi.fn();
    await render(RunChart, {
        rows,
        select,
        study: "a".repeat(64),
        workspace: "home",
        tenant: "demo",
        criteria: { rank_by: "accuracy", minimum_accuracy_pct: 0 },
    });
    return select;
}
const button = (name: string) =>
    page.getByRole("button", { name, exact: true });

it("swaps the two selected results, opens the matching run and excludes unpriced points only on cost", async () => {
    const rows = [item(1, null), item(2, 0.02), item(3, 0.003)];
    const select = await show(rows);
    const chart = page.getByRole("group", { name: "Accuracy by p95 latency" });
    await expect.element(chart).toBeVisible();
    await chart.getByRole("button", { name: /Inspect model-2/ }).click();
    await button("View run").click();
    expect(select).toHaveBeenCalledExactlyOnceWith(rows[1].run_id);
    await expect
        .element(page.getByRole("combobox", { name: "Compare to" }))
        .toHaveValue(rows[0].run_id + "-Generation");
    await button("Cost").click();
    const cost = page.getByRole("group", { name: "Accuracy by warm cost" });
    await expect.element(cost).toBeVisible();
    await expect
        .element(cost.getByRole("button", { name: /model-1/ }))
        .not.toBeInTheDocument();
    await expect.element(page.getByText(/1 unpriced hidden/)).toBeVisible();
    await expect
        .element(page.getByRole("combobox", { name: "Compare to" }))
        .toHaveValue(rows[2].run_id + "-Generation");
    await page.getByText("Price for a 70% margin").click();
    await page.getByRole("spinbutton", { name: /Other costs/ }).fill("0.01");
    await expect.element(page.getByText("$0.1", { exact: true })).toBeVisible();
    await expect
        .element(page.getByText("≥ $0.2", { exact: true }))
        .toBeVisible();
    const competitor = page.getByRole("spinbutton", {
        name: /Competitor price/,
    });
    await competitor.fill("0.2");
    await expect.element(page.getByText("70%", { exact: true })).toBeVisible();
    await competitor.fill("0.15");
    await expect.element(page.getByText("Cost above target")).toBeVisible();
    await expect.element(page.getByText("60%", { exact: true })).toBeVisible();
    await competitor.fill("0");
    await expect.element(page.getByRole("alert")).toHaveTextContent("positive");
    await competitor.fill("");
    await expect
        .element(page.getByText("≥ $0.2", { exact: true }))
        .toBeVisible();
});

it("keeps equal results individually selectable without inventing a price", async () => {
    const same = item(1, null);
    const other = { ...same, run_id: item(2, null).run_id, model: "model-2" };
    const select = await show([same, other]);
    await expect.element(button("Cost")).toBeDisabled();
    await expect
        .element(page.getByText("Warm cost / 1k correct"))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText("89 of 100 correct", { exact: true }).first())
        .toBeVisible();
    await page.getByText("Run details").click();
    await expect
        .element(page.getByText("model-2 · Generation", { exact: true }))
        .toBeVisible();
    await page
        .getByRole("combobox", { name: "Inspect" })
        .selectOptions(other.run_id + "-Generation");
    await button("View run").click();
    expect(select).toHaveBeenCalledWith(other.run_id);
    await expect
        .element(page.getByText("Price for a 70% margin"))
        .not.toBeInTheDocument();
});

it("keeps the chart in place but disables stale actions while a new ranking loads", async () => {
    const rows = [item(1, 0.02), item(2, 0.003)];
    const report = {
        study: "a".repeat(64),
        cases: 100,
        configurations: 2,
        unpriced: 0,
        matching: 2,
        choices: rows,
    };
    let finish!: (result: typeof report) => void;
    const next = new Promise<typeof report>((resolve) => {
        finish = resolve;
    });
    const load = vi.fn((url: string) =>
        url.includes("rank_by=cost") ? next : Promise.resolve(report),
    );
    const study: Study = {
        available: true,
        can_run: false,
        study: report.study,
        count: 100,
        backend: "cuda",
        hourly_usd: null,
        max_tokens: 8,
        models: rows.map((r) => r.model),
        runs: rows.map((r) => ({
            id: r.run_id,
            model: r.model,
            started: "2026-07-01T00:00:00Z",
            source: r.source,
            state: "completed" as const,
            rows: [],
        })),
    };
    const { rerender } = await render(Shortlist, {
        select: vi.fn(),
        load,
        study,
    });
    const plot = page.getByRole("group", { name: "Accuracy by p95 latency" });
    await expect.element(plot).toBeVisible();
    const original = plot.element();
    await page.getByRole("combobox", { name: "Rank by" }).selectOptions("cost");
    await expect.element(page.getByText("Updating comparison…")).toBeVisible();
    expect(original.isConnected).toBe(true);
    expect(original.closest("[inert][aria-busy=true]")).not.toBeNull();
    finish({ ...report, choices: [rows[1], rows[0]] });
    await expect
        .element(page.getByRole("group", { name: "Accuracy by warm cost" }))
        .toBeVisible();
    expect(original.closest("[inert]")).toBeNull();
    await expect
        .element(page.getByRole("combobox", { name: "Inspect" }))
        .toHaveValue(rows[1].run_id + "-Generation");

    const selected = page.getByRole("combobox", { name: "Inspect" });
    await selected.selectOptions(rows[0].run_id + "-Generation");
    const extra = { ...study.runs[0], id: item(3, null).run_id };
    await rerender({ study: { ...study, runs: [extra, ...study.runs] } });
    expect(original.isConnected).toBe(true);
    await expect
        .element(page.getByText("Updating comparison…"))
        .not.toBeInTheDocument();
    expect(load).toHaveBeenCalledTimes(3);
    await expect.element(selected).toHaveValue(rows[0].run_id + "-Generation");
    await rerender({ study: { ...study, runs: study.runs.slice(1) } });
    expect(original.isConnected).toBe(false);
    await expect
        .element(page.getByText(/Measurements could not be matched/))
        .toBeVisible();
});
