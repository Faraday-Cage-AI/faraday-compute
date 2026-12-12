import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { report } from "#lib/features/reviews/testing/fixtures.ts";
import { studioContext } from "#lib/state/context.ts";
import { createHarness } from "#lib/test/studio-harness.ts";
import { openReport } from "./open-report.ts";
import ReportTable from "./report-table.svelte";
import type { EvaluationReport } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const headers = () =>
    [...document.querySelectorAll("thead th")].map((th) =>
        th.textContent?.trim(),
    );

function show(reports: EvaluationReport[]) {
    const h = createHarness();
    render(ReportTable, {
        props: { reports },
        context: studioContext(h.studio),
    });
    return h;
}

it("offers the comparison command when there are no reports", async () => {
    const h = show([]);

    await expect
        .element(page.getByRole("heading", { name: "No comparison reports" }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Run a paired comparison with the CLI. Saved reports are available here for review.",
            ),
        )
        .toBeVisible();
    await page.getByRole("button", { name: "Comparison command" }).click();

    expect(h.studio.detail).toMatchObject({
        key: "compare-help",
        view: "compare-help",
        label: "CLI workflow",
    });
});

it("shows each report's models, origin and gate", async () => {
    show([
        report(),
        report({
            id: "51mu1a7ed0",
            evidence_kind: "synthetic",
            transport: "fixture",
            gate_passed: false,
            targets: { only: {} },
        }),
    ]);

    const cells = (row: number) =>
        page.getByRole("row").nth(row).getByRole("cell");
    const expectRow = async (row: number, values: (string | RegExp)[]) => {
        for (const [index, value] of values.entries())
            await expect
                .element(cells(row).nth(index))
                .toHaveTextContent(value);
    };
    await expectRow(1, ["f00d000001", "2", /customer\s*http/, "passed"]);
    await expectRow(2, ["51mu1a7ed0", "1", /synthetic\s*Simulated/, "blocked"]);
    expect(headers()).toEqual([
        "Report",
        "Models",
        "Origin",
        "Gate",
        "Actions",
    ]);
});

it("opens a report from its ID and from View report", async () => {
    const h = show([report()]);
    const expected = {
        key: "report:f00d000001cc",
        title: "Comparison f00d000001",
        label: "Evaluation report",
        view: "report",
        params: { id: "f00d000001cc" },
    };

    await page.getByRole("button", { name: "f00d000001", exact: true }).click();
    expect(h.studio.detail).toEqual(expected);

    h.studio.closeDetail();
    await page.getByRole("button", { name: "View report f00d000001" }).click();
    expect(h.studio.detail).toEqual(expected);
});

it("openReport names the report by its short ID", () => {
    const h = createHarness();
    openReport(h.studio, { id: "0123456789abcdef" });
    expect(h.studio.detail).toEqual({
        key: "report:0123456789abcdef",
        title: "Comparison 0123456789",
        label: "Evaluation report",
        view: "report",
        params: { id: "0123456789abcdef" },
    });
});
