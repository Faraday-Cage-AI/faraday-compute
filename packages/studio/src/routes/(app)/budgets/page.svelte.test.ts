import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { tick } from "svelte";
import { render } from "vitest-browser-svelte";
import {
    connectHarness,
    createHarness,
    deferred,
    until,
    response,
} from "#lib/test/studio-harness.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Summary } from "#lib/features/budgets/budget.ts";
import Page from "./+page.svelte";
import "../../layout.css";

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

const profile = {
    name: "team-compute",
    project: "inventory-review",
    limit_usd: "10.000000",
    available_usd: "1.250001",
    recorded_charges_usd: "0.750000",
    held_usd: "7.999999",
    finished_held_usd: "7.999999",
};

it("separates operator funds from the monthly budget and warns on a larger draft", async () => {
    await page.viewport(360, 800);
    const h = show("admin", { ...empty, compute_profile: profile });
    const section = page.getByRole("region", { name: "Compute allowance" });
    await expect.element(section.getByText("$1.250001 left")).toBeVisible();
    await expect
        .element(section.getByText(/Finished jobs account for \$7.999999/))
        .toBeVisible();
    await expect
        .element(section.getByRole("link", { name: "Review in Training" }))
        .toHaveAttribute("href", "/studio/training?review=holds");
    await expect
        .element(
            page.getByText(/evaluations and inference\.\s+Unsettled holds/),
        )
        .toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    await button("Set monthly budget").click();
    const dialog = page.getByRole("dialog");
    const input = dialog.getByLabelText("Monthly limit (USD)");
    await input.fill("100");
    const warning = dialog.getByText(/Only your operator can raise it/);
    await expect.element(warning).toBeVisible();
    await input.fill("4");
    await expect.element(warning).not.toBeInTheDocument();
    await button("Cancel").click();
    expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
});
it("hides the compute profile when workspace access changes", async () => {
    const h = show("admin", {
        ...empty,
        compute_profile: { ...profile, available_usd: "0" },
    });
    const section = page.getByRole("region", { name: "Compute allowance" });
    await expect.element(section).toBeVisible();
    await button("Set monthly budget").click();
    await page.getByLabelText("Monthly limit (USD)").fill("20");
    await expect
        .element(page.getByText(/inventory-review is exhausted/))
        .toBeVisible();
    await button("Cancel").click();
    h.studio.workspace!.workspace_role = "viewer";
    await expect.element(section).not.toBeInTheDocument();
});

const orders = {
    project: "inventory-review",
    recorded_usd: "1.000000",
    held_usd: "2.000000",
    active_compute_held_usd: "0.500000",
    finished_compute_held_usd: "1.500000",
    usage: empty.usage,
    archive_bytes: 1073741824,
};
it("starts an exact project limit from uncapped activity and previews the tighter balance", async () => {
    await page.viewport(360, 850);
    const h = show("admin", {
        ...empty,
        archive_bytes: orders.archive_bytes,
        project_usage: [orders],
        finished_compute_held_usd: "1.500000",
    });
    await expect
        .element(page.getByText(/Finished jobs still hold/))
        .toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(360);
    await button("Set limit for inventory-review").click();
    const box = page.getByRole("dialog");
    await expect
        .element(box.getByLabelText("Project name 1"))
        .toHaveValue(orders.project);
    await box.getByLabelText("Monthly limit (USD)").fill("10");
    await box.getByLabelText("Monthly storage reserve (USD)").fill("4");
    await box.getByLabelText("Project limit in USD 1").fill("5");
    await expect
        .element(
            box.getByText(
                /\$3.00 committed · \$2.00 available to inventory-review/,
            ),
        )
        .toBeVisible();
    await box.getByLabelText("Archive rate (USD per GiB-month)").fill("0.25");
    await expect
        .element(box.getByText(/\$3.25 committed · \$1.75 available/))
        .toBeVisible();
    await box.getByLabelText("Project limit in USD 1").fill("9");
    await expect
        .element(
            box.getByText(
                /\$2.75 available to inventory-review.*workspace limit/,
            ),
        )
        .toBeVisible();
    await box.getByLabelText("Project limit in USD 1").fill("3.25");
    await expect
        .element(box.getByText("Paid work blocked for inventory-review."))
        .toBeVisible();
    await button("Cancel").click();
    await button("Set monthly budget").click();
    await expect
        .element(box.getByLabelText("Project name 1"))
        .not.toBeInTheDocument();
    expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
});
it("recomputes project commitments for the selected reset period and blocks incomplete previews", async () => {
    const h = show("admin", { ...empty, project_usage: [orders] });
    await button("Set limit for inventory-review").click();
    const box = page.getByRole("dialog");
    await box.getByLabelText("Monthly limit (USD)").fill("10");
    await box.getByLabelText("Project limit in USD 1").fill("4");
    h.route = async () =>
        response(200, {
            ...empty,
            reset_day: 15,
            recorded_usd: "1.50",
            project_usage: [{ ...orders, recorded_usd: "1.50" }],
        });
    await box.getByLabelText("Reset day (UTC)").fill("15");
    await expect
        .element(box.getByText(/\$3.50 committed · \$0.50 available/))
        .toBeVisible();
    expect(h.calls.at(-1)?.path).toBe(
        "/v1/workspace-budget/preview?reset_day=15&include_projects=true",
    );
    h.route = async () => response(200, { ...empty, reset_day: 20 });
    await box.getByLabelText("Reset day (UTC)").fill("20");
    await expect.element(box.getByRole("alert")).toBeVisible();
    await expect.element(button("Save budget")).toBeDisabled();
});
it("searches beyond the first page of projects and limits the display to authorized admins", async () => {
    const project_usage = Array.from({ length: 12 }, (_, i) => ({
        ...orders,
        project: "demo-" + i,
    }));
    const h = show("admin", { ...empty, project_usage });
    await expect
        .element(button("Set limit for demo-11"))
        .not.toBeInTheDocument();
    await page.getByLabelText("Find a project").fill("DEMO-11");
    await expect.element(button("Set limit for demo-11")).toBeVisible();
    h.studio.workspace!.workspace_role = "operator";
    await expect
        .element(page.getByText("Project spending"))
        .not.toBeInTheDocument();
    await expect
        .element(button("Set limit for demo-11"))
        .not.toBeInTheDocument();
});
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

it("uses only the latest reset day's ledger and never submits a pending preview", async () => {
    const h = show("admin", empty);
    await button("Set monthly budget").click();
    const d = page.getByRole("dialog");
    const day = d.getByLabelText("Reset day (UTC)");
    const save = button("Save budget");
    await d.getByLabelText("Monthly limit (USD)").fill("10");
    await expect.element(d.getByText("$7.00", { exact: true })).toBeVisible();
    const slow = deferred<Response>();
    h.route = (path) =>
        path.endsWith("=28")
            ? slow.wait()
            : Promise.resolve(
                  response(200, {
                      revision: 0,
                      reset_day: 31,
                      period_start: "2028-01-31",
                      next_reset: "2028-02-29",
                      recorded_usd: "4.00",
                      held_usd: "2.00",
                  }),
              );
    await day.fill("28");
    await expect.element(save).toBeDisabled();
    expect(h.calls.at(-1)?.path).toBe(
        "/v1/workspace-budget/preview?reset_day=28",
    );
    await day.fill("31");
    await expect.element(d.getByText("$4.00", { exact: true })).toBeVisible();
    slow.resolve(response(200, { ...empty, reset_day: 28 }));
    await tick();
    await expect.element(save).toBeEnabled();
    await expect.element(d.getByText("$4.00", { exact: true })).toBeVisible();
    await expect.element(d.getByText(/Resets.*2028 UTC/)).toBeVisible();
    expect(h.calls.every((call) => call.options.method !== "POST")).toBe(true);
    await day.fill("1");
    await expect.element(d.getByText("$7.00", { exact: true })).toBeVisible();
});

it("refuses a stale preview when another admin edits the same policy", async () => {
    const h = show("admin", active);
    await button("Edit budget").click();
    const d = page.getByRole("dialog");
    h.route = async () =>
        response(200, { ...active, reset_day: 25, revision: 5 });
    await d.getByLabelText("Reset day (UTC)").fill("25");
    await expect
        .element(d.getByRole("alert"))
        .toHaveTextContent("Close and refresh");
    await expect.element(button("Save budget")).toBeDisabled();
    expect(h.calls.every((call) => call.options.method !== "POST")).toBe(true);
});

it("previews priced and pending archive bytes, then distinguishes the fixed reserve", async () => {
    const initial = {
        ...empty,
        archive_bytes: 2 ** 31,
        archive_pending_bytes: 2 ** 30,
        suggested_archive_usd_per_gib_month: "0.25",
    };
    const h = show("admin", initial);
    await button("Set monthly budget").click();
    const d = page.getByRole("dialog");
    await d.getByLabelText("Monthly limit (USD)").fill("10");
    await d.getByLabelText("Monthly storage reserve (USD)").fill("1");
    await button("Use the Models rate of $0.25").click();
    const rate = d.getByLabelText("Archive rate (USD per GiB-month)");
    await expect.element(rate).toHaveValue("0.25");
    await expect.element(d.getByText("$5.50", { exact: true })).toBeVisible();
    for (const incorrect of ["0", "1e-8", "1.000000001", "010"]) {
        await rate.fill(incorrect);
        await expect.element(button("Save budget")).toBeDisabled();
    }
    await rate.fill("0.00000001");
    await expect
        .element(d.getByText("$5.999999", { exact: true }))
        .toBeVisible();
    await rate.fill("0.25");
    h.route = async () =>
        response(200, {
            ...initial,
            revision: 1,
            limit_usd: "10",
            available_usd: "5.50",
            storage_reserve_usd: "1",
            archive_usd_per_gib_month: "0.25",
            archive_reserve_usd: "0.5",
        });
    await button("Save budget").click();
    await expect
        .element(page.getByText("Archive reserve", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(/1 GiB published/))
        .toHaveTextContent("1 GiB pending");
    expect(JSON.parse(String(h.calls.at(-1)?.options.body))).toMatchObject({
        archive_usd_per_gib_month: "0.25",
        storage_reserve_usd: "1",
    });
    await button("Edit budget").click();
    await expect.element(rate).toHaveValue("0.25");
    await rate.fill("");
    await expect.element(d.getByText(/Saving will turn off/)).toBeVisible();
    await expect.element(d.getByText("$6.00", { exact: true })).toBeVisible();
    h.route = async () =>
        response(200, {
            ...initial,
            revision: 2,
            limit_usd: "10",
            available_usd: "6",
        });
    await button("Save budget").click();
    await expect.element(button("Edit budget")).toBeVisible();
    expect(JSON.parse(String(h.calls.at(-1)?.options.body))).toMatchObject({
        archive_usd_per_gib_month: null,
    });
});

it("keeps unavailable archive data distinct from zero bytes", async () => {
    show("admin", { ...empty, archive_accounting_unavailable: true });
    await expect
        .element(page.getByText(/Only the fixed storage\s+reserve applies/))
        .toBeVisible();
    await button("Set monthly budget").click();
    await expect
        .element(page.getByRole("dialog").getByLabelText(/Archive rate/))
        .not.toBeInTheDocument();
});

it("keeps usage current between edits and discards a late read after opening the editor", async () => {
    const h = show("admin", active);
    await expect.element(button("Edit budget")).toBeVisible();
    h.route = async () =>
        response(200, {
            ...active,
            status: "exhausted",
            available_usd: "0.000000",
            held_usd: "4",
        });
    expect(await h.tick()).toBe(30000);
    await expect
        .element(page.getByText(/New paid work is blocked/))
        .toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    const reading = h.tick();
    await until(() => pending.requested);
    await button("Edit budget").click();
    const limit = page
        .getByRole("dialog")
        .getByLabelText("Monthly limit (USD)");
    await limit.fill("19");
    expect(h.studio.polls.has("budget.summary")).toBe(false);
    pending.resolve(response(200, empty));
    await reading;
    await expect.element(limit).toHaveValue("19");
    expect(h.studio.workspace?.budget_alert?.status).toBe("exhausted");
    await button("Cancel").click();
    h.route = async () => response(200, empty);
    await h.tick();
    await expect.element(button("Set monthly budget")).toBeVisible();
    expect(h.studio.workspace?.budget_alert).toBeUndefined();
});

it("labels a stale balance and suspends edits until a successful read", async () => {
    const h = show("admin", active);
    await expect.element(button("Edit budget")).toBeVisible();
    h.route = async () => response(503, {});
    await h.tick();
    await expect
        .element(page.getByText(/Showing the last known balance/))
        .toBeVisible();
    await expect.element(button("Edit budget")).toBeDisabled();
    h.route = async () => response(200, active);
    await button("Refresh").click();
    await expect.element(button("Edit budget")).toBeEnabled();
    await expect
        .element(page.getByText(/Showing the last known balance/))
        .not.toBeInTheDocument();
    h.route = async () => response(200, empty);
    await h.tick();
    await expect.element(button("Set monthly budget")).toBeVisible();
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
});

it("distinguishes an exhausted project from an available workspace on small screens", async () => {
    await page.viewport(360, 850);
    show("admin", {
        ...active,
        status: "ok",
        available_usd: "7.000000",
        storage_reserve_usd: "0",
        projects: [
            {
                project: "p".repeat(63),
                limit_usd: "2",
                status: "exhausted",
                available_usd: "0",
                over_limit_usd: "0",
                recorded_usd: "1",
                held_usd: "1",
            },
        ],
    });
    await expect
        .element(page.getByText(/New paid work is blocked for this\s+project/))
        .toBeVisible();
    await expect.element(page.getByText(/\$2.00 limit reached/)).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(360);
});
