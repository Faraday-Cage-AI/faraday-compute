import { expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import Readers from "./readers.svelte";
import type { Pass, Run } from "./efficiency.ts";

function sample(id: string, fast = false): Run {
    const count = 100;
    return {
        id,
        model: id,
        started: "2026-01-01T00:00:00Z",
        state: "completed",
        source: "local",
        rows: [
            {
                mode: "operands",
                document_layers: 10,
                field_kernel: fast ? "glossary" : "roles",
                bits: 4,
            } as Pass,
        ],
        reader: {
            count,
            correct: fast ? 73 : 84,
            seconds: fast ? 0.002 : 0.004,
            wording: { new: { count: 50, correct: fast ? 23 : 34 } },
            fit_s: 2,
            sha256: "0".repeat(64),
            documents: {},
        },
    };
}

it("distinguishes the expanded export from the glossary-only reader", async () => {
    const expanded = sample("B");
    expanded.rows[0].field_kernel = "expanded_roles";
    render(Readers, {
        runs: [sample("A"), expanded],
        count: 100,
        select: vi.fn(),
    });
    await page.getByText(/Compare CPU readers/).click();
    const rows = page.getByRole("row");
    await expect.element(rows.nth(1)).toHaveTextContent("field roles");
    await expect.element(rows.nth(2)).toHaveTextContent("expanded field roles");
});

it("reorders readers by task without assigning overall timings or wording scores to the task", async () => {
    const first = sample("A");
    const second = sample("B", true);
    first.reader!.documents = {
        repair: { count: 50, correct: 48 },
        parts: { count: 50, correct: 36 },
    };
    second.reader!.documents = {
        repair: { count: 50, correct: 26 },
        parts: { count: 50, correct: 47 },
    };
    render(Readers, { runs: [first, second], count: 100, select: vi.fn() });
    await page.getByText(/Compare CPU readers/).click();
    const task = page.getByRole("combobox", {
        name: "Compare reader accuracy by task",
    });
    const row = page.getByRole("row").nth(1);
    await expect.element(row).toHaveTextContent("84/100");
    await task.selectOptions("parts");
    await expect.element(row).toHaveTextContent("47/50");
    await expect.element(row).not.toHaveTextContent("23/50");
    await expect
        .element(page.getByText("Time averages all 100 records in memory."))
        .toBeVisible();
    await task.selectOptions("repair");
    await expect.element(row).toHaveTextContent("48/50");
});

it("compares CPU exports with the same coverage and opens the selected run", async () => {
    const select = vi.fn();
    const invalid = sample("wrong count");
    invalid.reader!.count = 99;
    render(Readers, {
        runs: [
            sample("A", true),
            sample("B"),
            invalid,
            { ...sample("partial"), state: "partial" },
            { ...sample("remote"), source: "aws" },
        ],
        count: 100,
        select,
    });
    await page.getByText(/Compare CPU readers/).click();
    const rows = page.getByRole("row");
    await expect.element(rows.nth(1)).toHaveTextContent("field roles");
    await expect.element(rows.nth(1)).toHaveTextContent("34/50");
    await expect.element(rows.nth(1)).toHaveTextContent("0.040 ms");
    await expect
        .element(page.getByRole("table"))
        .not.toHaveTextContent("wrong count");
    await expect
        .element(page.getByRole("table"))
        .not.toHaveTextContent("partial");
    await expect
        .element(page.getByRole("table"))
        .not.toHaveTextContent("remote");
    await page.getByRole("button", { name: /Time/ }).click();
    await expect.element(rows.nth(1)).toHaveTextContent("approved words");
    await page.getByRole("button", { name: /Open A/ }).click();
    expect(select).toHaveBeenCalledWith("A");
});
