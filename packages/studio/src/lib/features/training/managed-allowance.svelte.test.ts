import { expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { createHarness, connectHarness } from "#lib/test/studio-harness.ts";
import ManagedAllowance from "./managed-allowance.svelte";
import { sagemakerCatalog, writesOf } from "./testing/fixtures.ts";

const run = "a".repeat(32);
const catalog = sagemakerCatalog({
    compute_allowance: {
        available_usd: "0.410000",
        active_runs: 0,
        max_active_runs: 1,
        limit_usd: "10",
        recorded_charges_usd: "0",
        held_usd: "9.59",
    },
    compute_holds: {
        active_usd: "0",
        finished: {
            training_usd: "5.100000",
            serving_usd: "4.490000",
            total_usd: "9.590000",
            run_count: 1,
            items: [{ run_id: run, held_usd: "9.590000" }],
        },
    },
});

it("shows why the budget is held with zero active runs and opens the receipt", async () => {
    const h = connectHarness(createHarness());
    const view = await render(ManagedAllowance, {
        props: { catalog, showRuns: true },
        context: studioContext(h.studio),
    });
    await expect.element(view.getByText("$0.41 available")).toBeVisible();
    await view.getByText("$9.59 held for 1 finished run").click();
    await expect.element(view.getByText("Recorded charges")).toBeVisible();
    await expect.element(view.getByText("$5.1", { exact: true })).toBeVisible();
    await expect
        .element(view.getByText("$4.49", { exact: true }))
        .toBeVisible();
    await view.getByRole("button", { name: "Open run " + run }).click();
    expect(h.studio.detail).toMatchObject({
        view: "managed-run",
        params: { id: run },
    });
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps review inside the new run dialog with no nested run links", async () => {
    const h = connectHarness(createHarness());
    const view = await render(ManagedAllowance, {
        props: { catalog },
        context: studioContext(h.studio),
    });
    await view.getByText("$9.59 held for 1 finished run").click();
    await expect
        .element(view.getByText("Held for finished training"))
        .toBeVisible();
    await expect
        .element(view.getByRole("button", { name: "Open run " + run }))
        .not.toBeInTheDocument();
});

it("shows the complete GPU estimate separately from the balance and hides it on a stale receipt", async () => {
    const h = connectHarness(createHarness());
    const view = await render(ManagedAllowance, {
        props: { catalog, showRuns: true },
        context: studioContext(h.studio),
    });
    await view.getByText("$9.59 held for 1 finished run").click();
    const estimate = view.getByText("Estimated GPU cost for these holds");
    await expect.element(estimate).not.toBeInTheDocument();
    h.studio.managed.items = [
        {
            id: run,
            phase: "stopped",
            compute: [
                { stage: "training", held_usd: "5.1" },
                { stage: "serving", held_usd: "4.49" },
            ],
            compute_estimates: {
                training: { estimated_usd: "0.600747" },
                serving: { estimated_usd: "0.633899" },
            },
        },
    ];
    await expect.element(estimate).toBeVisible();
    await expect.element(view.getByText("$1.234646")).toBeVisible();
    await expect
        .element(view.getByText("Training $0.600747 · Serving $0.633899"))
        .toBeVisible();
    await expect.element(view.getByText("$0.41 available")).toBeVisible();
    h.studio.managed.items[0].compute = [];
    await expect.element(estimate).not.toBeInTheDocument();
    await expect
        .element(view.getByText("$9.59 held for 1 finished run"))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});
