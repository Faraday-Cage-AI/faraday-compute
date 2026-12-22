import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    companySession,
    connectHarness,
    createHarness,
} from "#lib/test/studio-harness.ts";
import LaunchBlockers from "./launch-blockers.svelte";
import type { CapacityBlock } from "./types.ts";

const link = () =>
    page.getByRole("link", { name: "Open Budgets in a new tab" });
const slot = { reason: "active_runs" } as const;
const project = {
    reason: "project",
    required_usd: "3",
    available_usd: "1",
} as const;
function show(first: CapacityBlock, checks?: CapacityBlock[]) {
    const tenant = "ws-a1234567890abcde";
    const h = connectHarness(createHarness(), {
        workspace_role: "admin",
        tenant,
    });
    const { studio } = h;
    studio.workspaceId = tenant;
    studio.token = "";
    studio.session = { ...companySession(), tenant };
    render(LaunchBlockers, {
        props: { first, checks },
        context: studioContext(studio),
    });
    return h;
}

it("opens only the signed-in workspace for a legacy funding response", async () => {
    const h = show(project);
    await expect
        .element(link())
        .toHaveAttribute(
            "href",
            "/studio/budgets?workspace=ws-a1234567890abcde",
        );
    await expect
        .element(page.getByText(/You can edit monthly limits/))
        .toBeVisible();
    h.studio.session = null;
    await expect.element(link()).not.toBeInTheDocument();
    expect(h.calls).toEqual([]);
});

it("offers a budget check for overlapping limits and removes it on role loss", async () => {
    const h = show(slot, [slot, { ...project, shortfall_usd: "2" }]);
    await expect.element(link()).toBeVisible();
    const workspace = h.studio.workspace;
    if (!workspace) throw new Error("Missing workspace");
    h.studio.workspace = { ...workspace, workspace_role: "operator" };
    await expect.element(link()).not.toBeInTheDocument();
    await expect.element(page.getByText(/Ask a workspace admin/)).toBeVisible();
    expect(h.calls).toEqual([]);
});

it("points to model verification instead of budget changes for missing files", async () => {
    const h = show({ reason: "model_files" });
    await expect
        .element(page.getByText(/Model files are unavailable/))
        .toBeVisible();
    await expect.element(link()).not.toBeInTheDocument();
    expect(h.calls).toEqual([]);
});

it("does not direct an admin to a spending control for a full queue", async () => {
    show(slot, [slot]);
    await expect
        .element(page.getByText(/All run slots are in use/))
        .toBeVisible();
    await expect.element(link()).not.toBeInTheDocument();
});

it("links a compute shortfall to the signed-in workspace without embedding money or a profile", async () => {
    const h = show({ ...project, reason: "compute" });
    const review = page.getByRole("link", {
        name: "Review compute holds in a new tab",
    });
    await expect
        .element(review)
        .toHaveAttribute(
            "href",
            "/studio/budgets?workspace=ws-a1234567890abcde&review=compute",
        );
    h.studio.token = "private";
    await expect.element(review).not.toBeInTheDocument();
    expect(h.calls).toEqual([]);
});
