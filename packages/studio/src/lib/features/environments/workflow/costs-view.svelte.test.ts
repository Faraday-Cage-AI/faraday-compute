import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { cleanup, render } from "vitest-browser-svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
} from "#lib/test/studio-harness.ts";
import { openWorkflowCosts } from "../open.ts";
import { workflowDetailViews } from "./detail-views.ts";
import { costPlan } from "./testing/fixtures.ts";
import type { CostPlan } from "./types.ts";

afterEach(() => {
    resetShell();
    vi.unstubAllGlobals();
});

const path = "/v1/environments/reports/run-id/cost-plan";

function setup(
    route: (
        url: string,
        init: RequestInit,
    ) => Response | Promise<Response> | undefined,
) {
    const h = connectHarness(createHarness());
    h.route = async (url, init) => (await route(url, init)) ?? h.normal(url);
    render(DetailHost, {
        props: { views: workflowDetailViews },
        context: studioContext(h.studio),
    });
    return h;
}

function show(data: CostPlan = costPlan()) {
    const state = { data };
    const h = setup((url, init) => {
        if (url === path && !init.method) return response(200, state.data);
        if (url === path && init.method === "POST") {
            const body = JSON.parse(String(init.body));
            return response(200, {
                ...costPlan(),
                revision: body.expected_revision + 1,
                record: { saved: true },
                spec: body.spec,
            });
        }
        if (url === `${path}/history`) return response(200, { items: [] });
    });
    openWorkflowCosts(h.studio, "run-id");
    return { h, state };
}

const dialog = () => page.getByRole("dialog");

it("test_unknown_stale_and_zero_costs_remain_distinct_and_references_are_escaped", async () => {
    show();
    await expect
        .element(
            dialog().getByText(
                "Planning estimates · synthetic · dev partition",
            ),
        )
        .toBeVisible();
    await expect
        .element(dialog().getByText("Unknown", { exact: true }).first())
        .toBeVisible();
    expect(dialog().element().textContent).not.toMatch(/\$0 entered/);
    await expect
        .element(dialog().getByText(/\$0\.01 measured request cost \/ task/))
        .toBeVisible();
    await expect
        .element(dialog().getByRole("button", { name: "1 missing input" }))
        .toBeVisible();
    cleanup();

    const stale = costPlan();
    stale.stale = true;
    stale.spec.models[0].reference = "<img src=x onerror=alert(1)>";
    stale.spec.models[0].price_date = "2026-12-10";
    stale.projection.rows[0].scenarios[0].monthly_usd = "0.000000";
    show(stale);
    await expect.element(dialog().getByText(/Totals are hidden/)).toBeVisible();
    await expect
        .element(
            dialog().getByText(
                "Price date 2026-12-10 · <img src=x onerror=alert(1)>",
            ),
        )
        .toBeVisible();
    expect(document.querySelector("[role=dialog] img")).toBeNull();
    await expect
        .element(dialog().getByText("$0", { exact: true }))
        .toBeVisible();
    await expect
        .element(dialog().getByRole("button", { name: "Use current charges" }))
        .toBeVisible();
});

it("test_closed_replaced_or_disconnected_dialogs_never_reopen_from_late_reads", async ({
    onTestFinished,
}) => {
    const warnings = vi.spyOn(console, "warn");
    onTestFinished(() => {
        warnings.mockRestore();
    });
    let reply = deferred<Response>();
    const h = setup((url) => (url === path ? reply.wait() : undefined));

    openWorkflowCosts(h.studio, "run-id");
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.closeDetail();
    reply.resolve(response(200, costPlan()));
    await Promise.resolve();
    expect(h.studio.detail).toBeNull();

    reply = deferred<Response>();
    openWorkflowCosts(h.studio, "run-id");
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.openDetail({
        key: "other",
        title: "Other",
        label: "Other",
        view: "other",
    });
    reply.resolve(response(200, costPlan()));
    await Promise.resolve();
    expect(h.studio.detail?.key).toBe("other");

    reply = deferred<Response>();
    openWorkflowCosts(h.studio, "run-id");
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.disconnect(false);
    reply.resolve(response(200, costPlan()));
    await Promise.resolve();
    expect(h.studio.detail).toBeNull();
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(0);
    expect(warnings.mock.calls.flat().join(" ")).not.toContain("derived_inert");
});

it("saving costs posts the basis and revision on screen and shows the saved plan", async () => {
    const { h } = show();
    await dialog().getByRole("button", { name: "Edit costs baseline" }).click();
    await expect.poll(() => h.studio.form?.title).toBe("Costs · baseline");
    await h.studio.form!.onSubmit(
        {
            training_usd: 5,
            price_date: "2026-12-10",
            reference: "Internal estimate",
            inference_billing: "included_in_hosting",
        },
        {} as HTMLFormElement,
    );
    const [save] = h.calls.filter((c) => c.options.method === "POST");
    expect(JSON.parse(String(save.options.body))).toMatchObject({
        basis_digest: "basis-digest",
        expected_revision: 0,
        spec: {
            models: [
                {
                    endpoint: "baseline",
                    training_usd: 5,
                    inference_billing: "included_in_hosting",
                },
            ],
        },
    });
    h.studio.closeForm();
    await expect
        .element(dialog().getByText(/· Saved version 1$/))
        .toBeVisible();
    await dialog().getByRole("button", { name: "Download history" }).click();
    await expect
        .poll(() => h.downloads.map((d) => d.filename))
        .toEqual(["workflow-cost-history-run-id.json"]);
});

it("an active comparison disables cost edits until it finishes", async () => {
    const active = costPlan();
    active.basis.active = true;
    active.stale = true;
    show(active);
    await expect
        .element(
            dialog().getByText(
                "Let the comparison finish before saving a cost plan.",
            ),
        )
        .toBeVisible();
    await expect
        .element(dialog().getByRole("button", { name: "Edit volumes" }))
        .toBeDisabled();
    await expect
        .element(dialog().getByRole("button", { name: "Edit costs baseline" }))
        .toBeDisabled();
    expect(
        dialog()
            .getByRole("button", { name: "Use current charges" })
            .elements(),
    ).toHaveLength(0);
});

it("says when the cost plan could not be loaded and leads back to the comparison", async () => {
    let fail = true;
    const h = setup((url) =>
        url === path
            ? fail
                ? response(500, { detail: "private" })
                : response(200, costPlan())
            : undefined,
    );
    openWorkflowCosts(h.studio, "run-id");
    await expect
        .element(dialog().getByText("Cost details could not be loaded."))
        .toBeVisible();
    fail = false;
    await dialog().getByRole("button", { name: "Try again" }).click();
    await expect
        .element(dialog().getByRole("button", { name: "Edit volumes" }))
        .toBeVisible();
    await dialog().getByRole("button", { name: "Back to comparison" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "environment-report:run-id",
        view: "environment-report",
    });
});
