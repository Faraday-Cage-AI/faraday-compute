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
