import { expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import type { Row } from "./comparison.ts";
import RunChart from "./run-chart.svelte";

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
    await page.getByRole("spinbutton").fill("0.01");
    await expect
        .element(page.getByText(/Charge about/))
        .toHaveTextContent("$0.2");
});

it("keeps equal results individually selectable without inventing a price", async () => {
    const same = item(1, null);
    const other = { ...same, run_id: item(2, null).run_id, model: "model-2" };
    const select = await show([same, other]);
    await expect.element(button("Cost")).toBeDisabled();
    await page
        .getByRole("combobox", { name: "Inspect" })
        .selectOptions(other.run_id + "-Generation");
    await button("View run").click();
    expect(select).toHaveBeenCalledWith(other.run_id);
    await expect
        .element(page.getByText("Price for a 70% margin"))
        .not.toBeInTheDocument();
});
