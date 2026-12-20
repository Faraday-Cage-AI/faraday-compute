import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { tick } from "svelte";
import { render } from "vitest-browser-svelte";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
} from "#lib/test/studio-harness.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Summary } from "#lib/features/budgets/budget.ts";
import Page from "./+page.svelte";

const empty: Summary = {
    revision: 0,
    period_start: "2026-12-01",
    next_reset: "2027-01-01",
    reset_day: 1,
    recorded_usd: "1.000000",
    held_usd: "2.000000",
    storage_reserve_usd: "0.000000",
    projects: [],
    usage: { training: { held_usd: "2", recorded_usd: "1" } },
};
const active: Summary = {
    ...empty,
    revision: 4,
    limit_usd: "10.000000",
    storage_reserve_usd: "5.000000",
    available_usd: "2.000000",
    status: "near",
};
const button = (name: string) =>
    page.getByRole("button", { name, exact: true });

beforeEach(async () => {
    await page.viewport(1280, 860);
});
afterEach(() => vi.unstubAllGlobals());

function show(role: "admin" | "viewer" | "operator", initial: Summary) {
    const h = connectHarness(createHarness(), { workspace_role: role });
    h.studio.page = "budgets";
    h.route = async () => response(200, initial);
    render(Page, { context: studioContext(h.studio) });
    return h;
}

it("applies a cap with a storage reserve and a project limit once", async () => {
    const h = show("admin", empty);
    await button("Set monthly budget").click();
    const dialog = page.getByRole("dialog");
    const save = button("Save budget");
    await expect.element(save).toBeDisabled();
    await dialog.getByLabelText("Monthly limit (USD)").fill("10");
    await dialog.getByLabelText("Monthly storage reserve (USD)").fill("11");
    await expect.element(save).toBeDisabled();
    await dialog.getByLabelText("Monthly storage reserve (USD)").fill("5");
    await button("Add project").click();
    await dialog.getByLabelText("Project name 1").fill("ops");
    await dialog.getByLabelText("Project limit in USD 1").fill("0.0000001");
    await expect.element(save).toBeDisabled();
    await dialog.getByLabelText("Project limit in USD 1").fill("2");
    await expect
        .element(dialog.getByText("$2.00", { exact: true }))
        .toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await save.click();
    await expect.element(button("Saving…")).toBeDisabled();
    const writes = h.calls.filter((c) => c.options.method === "POST");
    expect(writes).toHaveLength(1);
    expect(writes[0].path).toBe("/v1/workspace-budget");
    expect(JSON.parse(String(writes[0].options.body))).toEqual({
        expected_revision: 0,
        limit_usd: "10",
        reset_day: 1,
        storage_reserve_usd: "5",
        projects: [{ project: "ops", limit_usd: "2" }],
    });
    pending.resolve(response(200, { ...active, revision: 1 }));
    await expect.element(button("Edit budget")).toBeVisible();
    await expect.element(page.getByText(/At least 80%/)).toBeVisible();
    expect(h.studio.workspace?.budget_alert?.status).toBe("near");
});

it("preserves the submitted revision and prevents retrying an unconfirmed save", async () => {
    const h = show("admin", active);
    await button("Edit budget").click();
    const d = page.getByRole("dialog");
    await d.getByLabelText("Monthly storage reserve (USD)").fill("0");
    await d.getByLabelText("Monthly limit (USD)").fill("0");
    await expect
        .element(d.getByText("New paid work will be blocked."))
        .toBeVisible();
    h.route = async () => response(409, { detail: "Changed" });
    await button("Save budget").click();
    await expect
        .element(d.getByRole("alert"))
        .toHaveTextContent("Close and refresh");
    await expect.element(button("Save budget")).toBeDisabled();
    expect(JSON.parse(String(h.calls.at(-1)?.options.body))).toMatchObject({
        expected_revision: 4,
        limit_usd: "0",
    });
    await button("Cancel").click();
    h.route = async () => response(503, {});
    await button("Refresh").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t load");
    await expect.element(button("Edit budget")).not.toBeInTheDocument();
});

for (const role of ["operator", "viewer"] as const) {
    it("shows " + role + " usage without edit controls", async () => {
        const h = show(role, active);
        await expect
            .element(page.getByText("Available this month"))
            .toBeVisible();
        await expect.element(button("Edit budget")).not.toBeInTheDocument();
        expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
    });
}

it("keeps a draft on session renewal and dismisses it if admin access ends", async () => {
    const h = show("admin", active);
    await button("Edit budget").click();
    const dialog = page.getByRole("dialog");
    const limit = dialog.getByLabelText("Monthly limit (USD)");
    await limit.fill("17.50");
    const current = h.studio.workspace;
    if (!current) throw new Error("Expected a connected workspace");
    h.studio.workspace = { ...current, errors: [] };
    await tick();
    await expect.element(limit).toHaveValue("17.50");
    h.studio.workspace = { ...current, workspace_role: "viewer" };
    await expect.element(dialog).not.toBeInTheDocument();
    await expect.element(button("Edit budget")).not.toBeInTheDocument();
    expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
});
