import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import OnDemand from "./on-demand.svelte";
import type { FunctionRow } from "./on-demand.ts";

function fixture(model: string, id: string): FunctionRow {
    return {
        model,
        receipt: id,
        archive: id,
        group: "shared",
        method: "ensemble",
        traffic: "original-32",
        requests: 100,
        correct: 98,
        unsafe: 1,
        failures: 0,
        accuracy: 0.98,
        tasks: { release: { requests: 100, correct: 98, unsafe: 1 } },
        checkpoints: 2,
        direct_correct: 96,
        calls: 80,
        cold: 1,
        throttles: 1,
        billed_ms: 802,
        init_ms: 103,
        compile_s: 45,
        handler_p95_ms: 4,
        p50_ms: 21,
        p95_ms: 33,
        rps: 32,
        variable_usd: 0.00002,
        requests_usd: 0.000016,
        duration_usd: 0.000002,
        transfer_usd: 0.000002,
        overhead_usd: 0.0001,
        build_usd: 0,
        cost_usd: 0.00012,
        revenue_usd: 0.0006,
        cost_per_million: 0.019,
        usd_per_1000_correct: 0.00122,
        required_throughput_ratio: 0.67,
        margin: 0.8,
        standalone_margin: 0.63,
        max_other_hour: 0.4,
        meets_cost_target: true,
    };
}
it("keeps the active checkpoint selected after sorting and explains the overhead split", async () => {
    const rows = [
        fixture("qwen3-4b", "a"),
        fixture("qwen3-8b-refit", "b"),
        {
            ...fixture("qwen3-8b-refit", "c"),
            traffic: "final-32",
            group: "single",
            checkpoints: 1,
            margin: 0.63,
            meets_cost_target: false,
        },
    ];
    render(OnDemand, { records: rows, other: 0.25, build: 0 });
    await expect
        .element(page.getByRole("heading", { name: "Qwen3 8B refit" }))
        .toBeVisible();
    await expect
        .element(page.getByText(/With all overhead assigned/))
        .toHaveTextContent("63%");
    await page.getByRole("button", { name: /Qwen3 4B/ }).click();
    await page.getByRole("button", { name: /Checkpoint/ }).click();
    await expect
        .element(page.getByRole("heading", { name: "Qwen3 4B" }))
        .toBeVisible();
    await page.getByRole("combobox").selectOptions("final-32");
    await expect.element(page.getByText("Below target margin")).toBeVisible();
    await expect
        .element(page.getByText(/carries the full/))
        .toHaveTextContent("$0.25/h");
    await page.getByText("AWS usage and accuracy").click();
    await expect
        .element(page.getByText(/Direct scores/))
        .toHaveTextContent("96 correct locally");
});

it("sends only the selected example and clears stale answers", async () => {
    const calls: unknown[] = [];
    const records = [fixture("qwen3-8b-refit", "b"), fixture("qwen3-4b", "a")];
    render(OnDemand, {
        records,
        other: 0.25,
        build: 0,
        installed: ["b"],
        predict: async (archive, example) => {
            calls.push({ archive, example });
            return "hold";
        },
    });
    await page.getByText(/Try Qwen3 8B refit/).click();
    await page.getByRole("button", { name: "Run example" }).click();
    expect(calls).toEqual([
        {
            archive: "b",
            example: {
                task: "release",
                stock: 120,
                reserved: 33,
                order: 89,
                qa: "A",
            },
        },
    ]);
    await expect.element(page.getByText("hold", { exact: true })).toBeVisible();
    await page.getByLabelText("Reserved").fill("4");
    await expect
        .element(page.getByText("hold", { exact: true }))
        .not.toBeInTheDocument();
    await page.getByLabelText("Synthetic example").selectOptions("lookup");
    await page.getByLabelText("First item").selectOptions("SKU-61000-3");
    await page.getByRole("button", { name: "Run example" }).click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Choose two different items.");
    expect(calls).toHaveLength(1);
    await page.getByRole("button", { name: /Qwen3 4B/ }).click();
    await expect
        .element(page.getByRole("button", { name: "Run example" }))
        .not.toBeInTheDocument();
});

it("distinguishes an expanded comparison from the earlier average", async () => {
    const record = fixture("luciole-23b", "c");
    record.method = "expanded";
    render(OnDemand, { records: [record], other: 0.25, build: 0 });
    await expect
        .element(page.getByRole("button", { name: /Luciole 23B.*Expanded/ }))
        .toBeVisible();
    await page.getByText("AWS usage and accuracy").click();
    await expect
        .element(page.getByText(/Direct scores/))
        .toHaveTextContent("shifted and rescaled inputs");
});

it("queues independent examples and clears answers when the batch changes", async () => {
    const calls: unknown[] = [];
    render(OnDemand, {
        records: [fixture("qwen3-8b-refit", "b")],
        other: 0.25,
        build: 0,
        installed: ["b"],
        predict: async () => "unused",
        predictBatch: async (archive, examples) => {
            calls.push([archive, examples.map((x) => x.stock)]);
            return ["hold", "ship"];
        },
    });
    await page.getByText(/Try Qwen3 8B refit/).click();
    const add = page.getByRole("button", { name: "Add to batch" });
    await add.click();
    await page.getByLabelText("In stock").fill("122");
    await add.click();
    expect(calls).toHaveLength(0);
    await page.getByRole("button", { name: "Run batch" }).click();
    expect(calls).toEqual([["b", [120, 122]]]);
    await expect.element(page.getByText("ship", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Remove example 1" }).click();
    await expect
        .element(page.getByText("ship", { exact: true }))
        .not.toBeInTheDocument();
    await expect.element(page.getByText("Batch · 1 / 32")).toBeVisible();
});
