import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { tick } from "svelte";
import { render } from "vitest-browser-svelte";
import {
    companySession,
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
    await expect
        .element(box.getByText("80% warning at $8.00 · $0.75 to go"))
        .toBeVisible();
    await expect
        .element(box.getByText("80% warning at $4.00 · $0.75 to go"))
        .toBeVisible();
    // Keep the result and the action visible when editing the first field on a phone.
    box.element().scrollTop = 0;
    await tick();
    for (const item of [
        button("Save budget"),
        box.getByText("80% warning at $8.00 · $0.75 to go"),
    ]) {
        const bounds = item.element().getBoundingClientRect();
        expect(bounds.bottom).toBeLessThanOrEqual(
            box.element().getBoundingClientRect().bottom,
        );
        expect(bounds.top).toBeGreaterThan(0);
    }
    await box.getByLabelText("Project limit in USD 1").fill("4");
    await expect
        .element(box.getByText("Already at the 80% warning ($3.20)."))
        .toBeVisible();
    await box.getByLabelText("Project limit in USD 1").fill("9");
    await expect
        .element(
            box.getByText(
                /\$2.75 available to inventory-review.*workspace limit/,
            ),
        )
        .toBeVisible();
    // Use the project's own remaining funds, even when the workspace is tighter.
    await expect
        .element(box.getByText("80% warning at $7.20 · $3.95 to go"))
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
    pending.resolve(
        response(200, {
            ...active,
            revision: 1,
            projects: [
                {
                    project: "ops",
                    limit_usd: "2.000000",
                    available_usd: "2",
                    status: "ok",
                },
            ],
        }),
    );
    await expect.element(button("Edit budget")).toBeVisible();
    await expect.element(page.getByText(/At least 80%/)).toBeVisible();
    expect(h.studio.workspace?.budget_alert?.status).toBe("near");
});

it("checks a lost response without replaying the write, even if revisions skip", async () => {
    const h = show("admin", { ...active, history: [] });
    await button("Edit budget").click();
    await page.getByLabelText("Monthly limit (USD)").fill("0012.00");
    const pending = deferred<Response>();
    h.route = (path, opts) => {
        if (opts.method === "POST") throw new TypeError("connection lost");
        expect(path).toBe("/v1/workspace-budget?history=true");
        return pending.wait();
    };
    await button("Save budget").click();
    await expect.element(button("Checking…")).toBeDisabled();
    pending.resolve(
        response(200, {
            ...active,
            revision: 9,
            limit_usd: "12.000000",
            available_usd: "4",
        }),
    );
    await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
    await expect.element(button("Edit budget")).toBeVisible();
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(1);
    expect(h.studio.polls.has("budget.summary")).toBe(true);
});

it("shows every conflicting limit without allowing an overwrite from an old draft", async () => {
    await page.viewport(360, 780);
    const h = show("admin", active);
    await button("Edit budget").click();
    const d = page.getByRole("dialog");
    await d.getByLabelText("Monthly limit (USD)").fill("15");
    await button("Add project").click();
    await d.getByLabelText("Project name 1").fill("parts");
    await d.getByLabelText("Project limit in USD 1").fill("0");
    const updated = {
        ...active,
        revision: 6,
        limit_usd: "14.999999",
        archive_usd_per_gib_month: "0.00000001",
        projects: [
            {
                project: "ops",
                limit_usd: "1",
                status: "ok",
                available_usd: "1",
            },
        ],
    };
    h.route = (_, opts) =>
        opts.method === "POST" ? response(409, {}) : response(200, updated);
    await button("Save budget").click();
    const table = d.getByRole("table", { name: "Budget differences" });
    await expect.element(table).toBeVisible();
    await expect.element(table.getByText("$0.00000001")).toBeVisible();
    await expect.element(table.getByText("$14.999999")).toBeVisible();
    await expect.element(table.getByText("Project · parts")).toBeVisible();
    await expect.element(table.getByText("Project · ops")).toBeVisible();
    await expect.element(button("Review edits")).toBeDisabled();
    await expect.element(button("Save budget")).not.toBeInTheDocument();
    expect(d.element().scrollWidth).toBeLessThanOrEqual(
        d.element().clientWidth,
    );
    await button("View saved budget").click();
    await button("Edit budget").click();
    await expect
        .element(page.getByLabelText("Monthly limit (USD)"))
        .toHaveValue("14.999999");
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(1);
});

it("applies only selected settings to the latest revision and waits for Save", async () => {
    const h = show("admin", active);
    const d = page.getByRole("dialog");
    await button("Edit budget").click();
    await d.getByLabelText("Monthly limit (USD)").fill("18");
    await button("Add project").click();
    await d.getByLabelText("Project name 1").fill("parts");
    await d.getByLabelText("Project limit in USD 1").fill("8");
    const updated = {
        ...active,
        revision: 7,
        limit_usd: "25",
        reset_day: 5,
        archive_usd_per_gib_month: "0.025",
        projects: [
            {
                project: "ops",
                limit_usd: "2",
                available_usd: "2",
                status: "ok",
            },
        ],
    };
    h.route = (_, opts) =>
        opts.method === "POST" ? response(409, {}) : response(200, updated);
    const writes = () => h.calls.filter((c) => c.options.method === "POST");
    await button("Save budget").click();
    await d
        .getByRole("checkbox", { name: /Use draft for Project · parts/ })
        .click();
    await button("Review edits").click();
    await expect
        .element(d.getByLabelText("Monthly limit (USD)"))
        .toHaveValue("25");
    await expect.element(d.getByLabelText("Reset day (UTC)")).toHaveValue(5);
    await expect.element(d.getByLabelText("Project name 1")).toHaveValue("ops");
    await expect
        .element(d.getByLabelText("Project limit in USD 2"))
        .toHaveValue("8");
    expect(writes()).toHaveLength(1);
    h.route = () =>
        response(200, {
            ...updated,
            revision: 10,
            projects: [
                ...updated.projects,
                {
                    project: "parts",
                    limit_usd: "8.000000",
                    available_usd: "8",
                    status: "ok",
                },
            ],
        });
    await button("Save budget").click();
    await expect.element(d).not.toBeInTheDocument();
    expect(writes()).toHaveLength(2);
    expect(JSON.parse(String(writes()[1].options.body))).toEqual({
        expected_revision: 7,
        limit_usd: "25",
        storage_reserve_usd: "5",
        archive_usd_per_gib_month: "0.025",
        reset_day: 5,
        projects: [
            { project: "ops", limit_usd: "2" },
            { project: "parts", limit_usd: "8" },
        ],
    });
});

it("checks again after a failed confirmation without posting a second time", async () => {
    const h = show("admin", active);
    await button("Edit budget").click();
    await page.getByLabelText("Monthly limit (USD)").fill("13");
    h.route = () => response(503, {});
    await button("Save budget").click();
    await expect.element(button("Check again")).toBeEnabled();
    h.route = () =>
        response(200, { ...active, revision: 6, limit_usd: "13.000000" });
    await button("Check again").click();
    await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(1);
});

it("requires an explicit edit before retrying a write that never reached the ledger", async () => {
    const h = show("admin", active);
    await button("Edit budget").click();
    await page.getByLabelText("Monthly limit (USD)").fill("19");
    h.route = (_, opts) =>
        opts.method === "POST" ? response(503, {}) : response(200, active);
    await button("Save budget").click();
    await expect.element(button("Keep editing")).toBeVisible();
    await expect.element(button("Save budget")).not.toBeInTheDocument();
    await button("Keep editing").click();
    await expect
        .element(page.getByLabelText("Monthly limit (USD)"))
        .toHaveValue("19");
    await expect.element(button("Save budget")).toBeEnabled();
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(1);
});

it("discards an outstanding confirmation after the admin loses access", async () => {
    const h = show("admin", active);
    await button("Edit budget").click();
    await page.getByLabelText("Monthly limit (USD)").fill("12");
    const pending = deferred<Response>();
    h.route = (_, opts) =>
        opts.method === "POST" ? response(200, "malformed") : pending.wait();
    await button("Save budget").click();
    await expect.element(button("Checking…")).toBeVisible();
    h.route = () => response(200, empty);
    h.studio.workspace!.workspace_role = "viewer";
    await tick();
    pending.resolve(
        response(200, { ...active, revision: 8, limit_usd: "12.000000" }),
    );
    await expect.element(page.getByRole("dialog")).not.toBeInTheDocument();
    await expect.element(button("Edit budget")).not.toBeInTheDocument();
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(1);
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
        .toHaveTextContent("Couldn’t check the saved budget");
    await expect.element(button("Save budget")).not.toBeInTheDocument();
    await button("Check again").click();
    const posts = h.calls.filter((c) => c.options.method === "POST");
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0].options.body))).toMatchObject({
        expected_revision: 4,
        limit_usd: "0",
    });
    h.route = async () => response(503, {});
    await button("Cancel").click();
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

it("shows each shortfall before choosing a cap, then clears it when the target fits", async () => {
    await page.viewport(320, 760);
    const h = show("admin", {
        ...active,
        compute_profile: profile,
        projects: [
            {
                project: "orders",
                limit_usd: "4",
                available_usd: "1",
                recorded_usd: "1",
                held_usd: "2",
                over_limit_usd: "0",
                status: "ok",
            },
        ],
        project_usage: [
            { project: "orders", recorded_usd: "1", held_usd: "2", usage: {} },
        ],
    });
    await button("Edit budget").click();
    await button("Calculate limit").click();
    const calc = page.getByRole("region", { name: "Budget calculator" });
    const target = calc.getByLabelText("Desired balance (USD)");
    await target.fill("2");
    await expect
        .element(
            calc.getByText(/Compute for inventory-review is \$0.749999 short/),
        )
        .toBeVisible();
    await expect
        .element(calc.getByText(/Project orders is \$1.00 short/))
        .toBeVisible();
    await expect.element(button("Use $10.00 limit")).toBeEnabled();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    await target.fill("1");
    await expect.element(calc.getByText(/short/)).not.toBeInTheDocument();
    await expect.element(button("Use $9.00 limit")).toBeEnabled();
    await expect.element(button("Save budget")).toBeDisabled();
    expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
});

it("includes overages and rounded project archives in the shortfall without increasing the cap", async () => {
    const h = show("admin", {
        ...active,
        archive_bytes: 1,
        archive_usd_per_gib_month: "0.01",
        compute_profile: { ...profile, available_usd: "0", held_usd: "10.25" },
        projects: [
            {
                project: "orders",
                limit_usd: "2",
                available_usd: "0",
                recorded_usd: "1",
                held_usd: "2",
                over_limit_usd: "1.000001",
                status: "exhausted",
            },
        ],
        project_usage: [
            {
                project: "orders",
                recorded_usd: "1",
                held_usd: "2",
                archive_bytes: 1,
                usage: {},
            },
        ],
    });
    await button("Edit budget").click();
    await button("Calculate limit").click();
    const calc = page.getByRole("region", { name: "Budget calculator" });
    const target = calc.getByLabelText("Desired balance (USD)");
    await target.fill("1");
    await expect
        .element(calc.getByText(/Compute for inventory-review is \$2.00 short/))
        .toBeVisible();
    await expect
        .element(calc.getByText(/Project orders is \$2.000001 short/))
        .toBeVisible();
    await expect.element(button("Use $9.000001 limit")).toBeEnabled();
    await target.fill("0");
    await expect.element(calc.getByText(/short/)).not.toBeInTheDocument();
    expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
});

it("recalculates a target after a reset change, including reserve and rounded archive bytes", async () => {
    const h = show("admin", { ...empty, archive_bytes: 1 });
    await button("Set monthly budget").click();
    const d = page.getByRole("dialog");
    await d.getByLabelText("Monthly storage reserve (USD)").fill("0.10");
    await d.getByLabelText("Archive rate (USD per GiB-month)").fill("0.01");
    await button("Calculate limit").click();
    const target = d.getByLabelText("Desired balance (USD)");
    await target.fill("1e3");
    await expect.element(d.getByText(/Enter a USD balance/)).toBeVisible();
    await target.fill("1000000000");
    await expect.element(d.getByText(/would exceed/)).toBeVisible();
    await target.fill("5");
    await expect.element(button("Use $8.100001 limit")).toBeEnabled();
    await expect
        .element(d.getByText(/Compute allowance unverified/))
        .toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await d.getByLabelText("Reset day (UTC)").fill("15");
    await expect.element(button("Use $8.100001 limit")).not.toBeInTheDocument();
    await expect.element(button("Save budget")).toBeDisabled();
    pending.resolve(
        response(200, {
            ...empty,
            reset_day: 15,
            recorded_usd: "2.1",
            archive_bytes: 1,
        }),
    );
    await button("Use $9.200001 limit").click();
    await expect
        .element(d.getByLabelText("Monthly limit (USD)"))
        .toHaveValue("9.200001");
    await expect.element(d.getByText("$5.00", { exact: true })).toBeVisible();
    await button("Calculate limit").click();
    await d.getByLabelText("Desired balance (USD)").fill("12");
    await button("Close calculator").click();
    await expect
        .element(d.getByLabelText("Monthly limit (USD)"))
        .toHaveValue("9.200001");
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
            storage_reserve_usd: "1",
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

const emailPath = "/v1/workspace-budget/email";
const preference = {
    enabled: false,
    available: true,
    revision: 0,
    last_attempt_at: null,
    last_status: null,
};

function withEmail(available = true) {
    const h = connectHarness(createHarness(), { workspace_role: "admin" });
    h.studio.page = "budgets";
    h.studio.token = "";
    h.studio.session = companySession();
    h.route = async (path) =>
        response(
            200,
            path === emailPath ? { ...preference, available } : active,
        );
    render(Page, { context: studioContext(h.studio) });
    return h;
}

it("keeps in-app warnings available when the operator has no email sender", async () => {
    const h = withEmail(false);
    await expect.element(page.getByText(/Email delivery is off/)).toBeVisible();
    await expect
        .element(button("Turn on budget emails"))
        .not.toBeInTheDocument();
    await expect.element(button("Edit budget")).toBeEnabled();
    expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
});

it("opts in the signed-in admin with no recipient override and stops polling after opt-out", async () => {
    await page.viewport(360, 800);
    const h = withEmail();
    const on = button("Turn on budget emails");
    const off = button("Turn off budget emails");
    await expect.element(on).toBeVisible();
    await expect
        .element(page.getByText(/Get these alerts at operator@example.com/))
        .toBeVisible();
    let state = { ...preference };
    h.route = async (path, opts) => {
        if (path !== emailPath) return response(200, active);
        if (opts.method === "POST") {
            const body = JSON.parse(String(opts.body));
            expect(body).toEqual({
                enabled: !state.enabled,
                expected_revision: state.revision,
            });
            state = {
                ...state,
                enabled: body.enabled,
                revision: state.revision + 1,
            };
        }
        return response(200, state);
    };
    await on.click();
    await expect.element(off).toBeEnabled();
    expect(h.studio.polls.has("budget.email")).toBe(true);
    await off.click();
    await expect.element(on).toBeEnabled();
    expect(h.studio.polls.has("budget.email")).toBe(false);
    expect(state.revision).toBe(2);
    expect(
        h.calls.filter((r) => r.options.method === "POST").map((r) => r.path),
    ).toEqual([emailPath, emailPath]);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(360);
});

it("reloads a conflicting email setting and hides it immediately on admin revocation", async () => {
    const h = withEmail();
    const on = button("Turn on budget emails");
    await expect.element(on).toBeVisible();
    h.route = async (path, opts) =>
        path !== emailPath
            ? response(200, active)
            : opts.method === "POST"
              ? response(409, { detail: "stale" })
              : response(200, {
                    ...preference,
                    enabled: true,
                    revision: 1,
                    last_status: "unconfirmed",
                    last_attempt_at: "2026-11-10T08:00:00Z",
                });
    await on.click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t confirm");
    await button("Reload setting").click();
    await expect
        .element(page.getByText(/Last email unconfirmed/))
        .toBeVisible();
    h.studio.workspace!.workspace_role = "operator";
    await expect
        .element(page.getByRole("region", { name: "Budget alerts" }))
        .not.toBeInTheDocument();
    expect(h.studio.polls.has("budget.email")).toBe(false);
});

it("ignores an email response from the previous workspace", async () => {
    const h = withEmail();
    const on = button("Turn on budget emails");
    await expect.element(on).toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await on.click();
    await until(() => pending.requested);
    h.route = async (path) =>
        response(
            200,
            path === emailPath ? { ...preference, available: false } : active,
        );
    h.studio.workspaceId = "ws-0123012301230123";
    h.studio.epoch++;
    await tick();
    pending.resolve(
        response(200, { ...preference, enabled: true, revision: 1 }),
    );
    await expect.element(page.getByText(/Email delivery is off/)).toBeVisible();
    await expect
        .element(button("Turn off budget emails"))
        .not.toBeInTheDocument();
    expect(h.studio.polls.has("budget.email")).toBe(false);
});

const requests: Summary = {
    ...empty,
    held_usd: "0.100001",
    usage: { inference: { held_usd: "0.100001", recorded_usd: "0" } },
};
const receipt = {
    request_id: "f72d3da5-eaa5-4981-891b-183fde1bb3c9",
    project: "orders",
    endpoint: "warehouse",
    budget: "weekly",
    started_at: "2026-11-30T10:00:00Z",
    review_required: false,
    status: "completed",
    held_usd: "0.100001",
};
function report(held_usd = "0.100001") {
    const zero = { count: 0, held_usd: "0.000000" };
    const total = { count: 1, held_usd };
    return {
        total,
        project: null,
        status: null,
        next_after: null,
        items: [{ ...receipt, held_usd }],
        by_status: {
            pending: zero,
            failed: zero,
            unknown: zero,
            completed: total,
        },
    };
}

it("withholds mismatched request balances until both reads agree", async () => {
    const h = show("admin", requests);
    const open = button("Review request holds");
    await expect.element(open).toBeVisible();
    const request = button("warehouse · f72d3da5-e · Open request");
    const path = "/v1/workspace-budget/request-holds";
    let current = report("0.100000");
    h.route = async (p) =>
        response(200, p.startsWith(path) ? current : requests);
    await open.click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Request holds changed");
    await expect.element(request).not.toBeInTheDocument();
    current = report();
    await button("Refresh balances").click();
    await expect.element(request).toBeVisible();
    await request.click();
    expect(h.studio.detail?.params?.id).toBe(receipt.request_id);
    expect(
        h.calls.every((c) => !c.options.method || c.options.method === "GET"),
    ).toBe(true);
});

it("ignores late receipts after losing admin rights, even with a request in flight", async () => {
    const h = show("admin", requests);
    const open = button("Review request holds");
    await expect.element(open).toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await open.click();
    await until(() => pending.requested);
    const prior = h.studio.workspace;
    if (!prior) throw new Error("Workspace missing");
    h.route = async () => response(200, requests);
    h.studio.workspace = { ...prior, workspace_role: "operator" };
    await tick();
    pending.resolve(response(200, report()));
    await expect.element(open).not.toBeInTheDocument();
    await expect.element(page.getByText(/warehouse/)).not.toBeInTheDocument();
});

it("does not show receipts when the report omits an outcome", async () => {
    const h = show("admin", requests);
    const open = button("Review request holds");
    await expect.element(open).toBeVisible();
    h.route = async () => response(200, { ...report(), by_status: {} });
    await open.click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t verify request holds");
    await expect.element(page.getByText(/warehouse/)).not.toBeInTheDocument();
});

const withCompute = {
    ...empty,
    active_compute_held_usd: "0.000000",
    finished_compute_held_usd: "2.000000",
};
function computeReport(status: "active" | "needs_evidence") {
    const zero = { count: 0, held_usd: "0.000000" };
    const total = { count: 1, held_usd: "2.000000" };
    return {
        total,
        project: null,
        profile: null,
        status: null,
        next_after: null,
        items: [
            {
                run_id: "a".repeat(32),
                profile: "first",
                project: "orders",
                kind: "training",
                created_at: receipt.started_at,
                status,
                held_usd: total.held_usd,
            },
        ],
        by_status: {
            active: zero,
            needs_cleanup: zero,
            needs_evidence: zero,
            [status]: total,
        },
    };
}

it("compares active and finished compute even when the grand total matches", async () => {
    const h = show("admin", withCompute);
    const open = button("Review compute holds");
    await expect.element(open).toBeVisible();
    const row = button("Training · aaaaaaaaaa · Open run");
    const path = "/v1/workspace-budget/compute-holds";
    let current = computeReport("active");
    h.route = async (p) =>
        response(200, p.startsWith(path) ? current : withCompute);
    await open.click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Compute holds changed");
    await expect.element(row).not.toBeInTheDocument();
    current = computeReport("needs_evidence");
    await button("Refresh balances").click();
    await expect.element(row).toBeVisible();
    await row.click();
    expect(h.studio.detail?.params).toMatchObject({
        id: "a".repeat(32),
        section: "charges",
    });
    expect(
        h.calls.every((c) => !c.options.method || c.options.method === "GET"),
    ).toBe(true);
});

it("ignores a late compute report after an admin role change", async () => {
    const h = show("admin", withCompute);
    const open = button("Review compute holds");
    await expect.element(open).toBeVisible();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    await open.click();
    await until(() => pending.requested);
    const prior = h.studio.workspace;
    if (!prior) throw new Error("Workspace missing");
    h.route = async () => response(200, withCompute);
    h.studio.workspace = { ...prior, workspace_role: "operator" };
    await tick();
    pending.resolve(response(200, computeReport("needs_evidence")));
    await expect.element(open).not.toBeInTheDocument();
    await expect.element(page.getByText(/aaaaaaaaaa/)).not.toBeInTheDocument();
});

function billingReview(paged = false, retired = false) {
    const total = paged
        ? { count: 12, held_usd: "24.000000" }
        : { count: 3, held_usd: "6.000000" };
    const summary = {
        ...withCompute,
        held_usd: total.held_usd,
        finished_compute_held_usd: total.held_usd,
        compute_profile: {
            ...profile,
            name: retired ? "current" : "first",
            held_usd: retired ? "0.000000" : total.held_usd,
            finished_held_usd: retired ? "0.000000" : total.held_usd,
        },
    };
    const h = show("admin", summary);
    const base = computeReport("needs_evidence");
    const item = base.items[0];
    const items = [
        { ...item, billing_status: "ready" },
        {
            ...item,
            run_id: "b".repeat(32),
            kind: "evaluation",
            billing_status: "ready",
        },
        { ...item, run_id: "c".repeat(32), billing_status: "check_receipt" },
    ];
    if (paged) {
        for (let i = 0; i < 9; i++)
            items.push({ ...items[0], run_id: String(i).repeat(32) });
    }
    const basic = items.map((r) => ({ ...r, billing_status: undefined }));
    h.route = async (p) => {
        const url = new URL(p, "https://studio.example");
        const review = url.pathname.endsWith("/aws-billing");
        if (!review && !url.pathname.endsWith("/compute-holds"))
            return response(200, summary);
        const after = Number(url.searchParams.get("after"));
        return response(200, {
            ...base,
            total,
            profile: url.searchParams.get("profile"),
            status: url.searchParams.get("status"),
            by_status: { ...base.by_status, needs_evidence: total },
            next_after: paged && !after ? 10 : null,
            items: (review ? items : basic).slice(after, after + 10),
        });
    };
    return { h, items };
}

async function openBilling() {
    await button("Review compute holds").click();
    const filter = page.getByLabelText(
        "Filter compute holds by project or profile",
    );
    await expect.element(button("Check AWS billing")).not.toBeInTheDocument();
    await filter.selectOptions("@first");
    await button("Check AWS billing").click();
    return filter;
}

for (const grouped of [false, true]) {
    it(`keeps the billing scope with an older operator (grouped=${grouped})`, async () => {
        const { h } = billingReview(false, grouped);
        const route = h.route;
        const reads: string[] = [];
        h.route = async (path, options) => {
            if (path.includes("/aws-billing")) {
                reads.push(path);
                if (path.includes("review_stops="))
                    return response(422, {
                        detail: [
                            {
                                loc: ["field"],
                                msg: "Remove the unsupported field.",
                                type: "extra_forbidden",
                            },
                        ],
                    });
            }
            return route(path, options);
        };
        if (grouped) {
            await button("Review compute holds").click();
            await button("Review AWS by profile").click();
        } else await openBilling();
        await expect
            .element(
                page
                    .getByRole("region", { name: "Compute holds" })
                    .getByRole("status"),
            )
            .toHaveTextContent("2 of 3 stages on this page eligible");
        expect(reads).toHaveLength(2);
        expect(reads[1]).toContain(
            grouped ? "group_by_profile=true" : "profile=first",
        );
        expect(reads[0]).toBe(reads[1] + "&review_stops=true");
        await expect
            .element(button("Copy cancellation review"))
            .not.toBeInTheDocument();
    });
}

for (const status of [403, 422]) {
    it(`keeps billing errors visible without retrying permission or filter failures (${status})`, async () => {
        const { h } = billingReview();
        const route = h.route;
        h.route = async (path, options) =>
            path.includes("/aws-billing")
                ? response(status, {
                      detail: [
                          {
                              loc: ["profile"],
                              msg: "Unavailable",
                              type:
                                  status === 422
                                      ? "value_error"
                                      : "extra_forbidden",
                          },
                      ],
                  })
                : route(path, options);
        await openBilling();
        await expect
            .element(
                page.getByText("Couldn’t verify compute holds.", {
                    exact: false,
                }),
            )
            .toBeVisible();
        expect(
            h.calls.filter((c) => c.path.includes("/aws-billing")),
        ).toHaveLength(1);
    });
}

it("separates a stopped stage from the AWS bill on mobile and copies only the preview", async () => {
    await page.viewport(320, 840);
    const { h, items } = billingReview();
    Object.assign(items[0], {
        billing_status: "check_receipt",
        receipt_check: "missing_training_meter",
    });
    Object.assign(items[2], {
        kind: "evaluation",
        receipt_check: "before_dispatch",
    });
    const filter = await openBilling();
    await expect
        .element(page.getByText("Stopped before dispatch"))
        .toBeVisible();
    await expect
        .element(page.getByText("No training meter saved"))
        .toBeVisible();
    await expect
        .element(page.getByText(/1 of 3 stages/))
        .toHaveTextContent("$2.00 reserved");
    await page.getByText("Review this reservation").click();
    const clipboard = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
    await button("Copy cancellation review").click();
    expect(clipboard).toHaveBeenCalledWith(
        "faraday managed review-cancellation " + "c".repeat(32) + " serving",
    );
    expect(h.calls.some((c) => c.path.includes("review_stops=true"))).toBe(
        true,
    );
    expect(
        h.calls.every((c) => !c.options.method || c.options.method === "GET"),
    ).toBe(true);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(320);
    await filter.selectOptions("");
    await expect
        .element(button("Copy cancellation review"))
        .not.toBeInTheDocument();
});

it("refuses ambiguous cancellation and billing instructions", async () => {
    const { items } = billingReview();
    Object.assign(items[0], { receipt_check: "before_dispatch" });
    await openBilling();
    await expect
        .element(button("Copy billing command"))
        .not.toBeInTheDocument();
    await expect
        .element(button("Copy cancellation review"))
        .not.toBeInTheDocument();
    await expect.element(button("Refresh balances")).toBeVisible();
});

it("copies only eligible AWS stages on the current profile, mapping evaluation to serving", async () => {
    await page.viewport(320, 840);
    const { h } = billingReview();
    const filter = await openBilling();
    await expect
        .element(page.getByText(/2 of 3 stages/))
        .toHaveTextContent("$4.00 reserved");
    const command = page.getByText(/^faraday managed aws-billing-batch/);
    await expect.element(command).not.toBeVisible();
    await page.getByText("Show command and review steps").click();
    await expect.element(command).toBeVisible();
    await expect.element(page.getByText("Check the run receipt")).toBeVisible();
    const clipboard = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
    await button("Copy billing command").click();
    expect(clipboard).toHaveBeenCalledWith(
        "faraday managed aws-billing-batch " +
            "a".repeat(32) +
            ":training " +
            "b".repeat(32) +
            ":serving",
    );
    await button("Copy review command").click();
    expect(clipboard).toHaveBeenLastCalledWith(
        `faraday managed settle-aws ${"a".repeat(32)}:training ${"b".repeat(32)}:serving --request request.json --response response.json`,
    );
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(320);
    await filter.selectOptions("");
    await expect.element(button("Copy review command")).not.toBeInTheDocument();
    await expect
        .element(button("Copy billing command"))
        .not.toBeInTheDocument();
    expect(
        h.calls.every((c) => !c.options.method || c.options.method === "GET"),
    ).toBe(true);
});

it("previews one eligible evaluation from Budgets without selecting a different stage", async () => {
    const { items, h } = billingReview();
    items[0].billing_status = "today";
    await openBilling();
    const clipboard = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
    await button("Copy billing command").click();
    expect(clipboard).toHaveBeenLastCalledWith(
        `faraday managed aws-billing ${"b".repeat(32)} serving`,
    );
    await button("Copy review command").click();
    expect(clipboard).toHaveBeenLastCalledWith(
        `faraday managed settle-aws ${"b".repeat(32)}:serving --request request.json --response response.json`,
    );
    expect(
        h.calls.every((c) => !c.options.method || c.options.method === "GET"),
    ).toBe(true);
});

it("keeps AWS review while filtering and copies only the selected page", async () => {
    const { h } = billingReview(true);
    await openBilling();
    await expect.element(page.getByText(/9 of 10 stages/)).toBeVisible();
    await page.getByRole("button", { name: /Check charge · 12/i }).click();
    await expect.element(button("Hide AWS review")).toBeVisible();
    await button("Next holds").click();
    await expect
        .element(page.getByText(/2 of 2 stages/))
        .toHaveTextContent("$4.00 reserved");
    const last = new URL(h.calls.at(-1)!.path, "https://studio.example");
    expect(last.pathname).toBe("/v1/workspace-budget/aws-billing");
    expect(last.searchParams.get("status")).toBe("needs_evidence");
    expect(last.searchParams.get("after")).toBe("10");
    await page.getByText("Show command and review steps").click();
    await expect
        .element(page.getByText(/^faraday managed aws-billing-batch/))
        .toHaveTextContent(
            "faraday managed aws-billing-batch " +
                "7".repeat(32) +
                ":training " +
                "8".repeat(32) +
                ":training",
        );
    await expect
        .element(page.getByText(/^faraday managed settle-aws/))
        .toHaveTextContent(
            `faraday managed settle-aws ${"7".repeat(32)}:training ${"8".repeat(32)}:training --request request.json --response response.json`,
        );
    await page.getByRole("button", { name: /All · 12/i }).click();
    await expect.element(page.getByText(/9 of 10 stages/)).toBeVisible();
    await expect.element(button("Previous holds")).toBeDisabled();
});

it("includes Go reservations without linking to a missing run or offering to settle them", async () => {
    await page.viewport(320, 840);
    const { items } = billingReview();
    Object.assign(items[2], { operator: "go" });
    await openBilling();
    await expect
        .element(page.getByText("Review in the Go operator"))
        .toBeVisible();
    await expect.element(page.getByText("Training · cccccccccc")).toBeVisible();
    await expect
        .element(button("Training · cccccccccc · Open run"))
        .not.toBeInTheDocument();
    await expect
        .element(button("Training · aaaaaaaaaa · Open run"))
        .toBeVisible();
    await page.getByText("Show command and review steps").click();
    await expect
        .element(page.getByText(/^faraday managed settle-aws/))
        .not.toHaveTextContent("c".repeat(32));
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(320);
});

it.each([
    "duplicate",
    "malformed",
    "unrecognized",
    "Go marked ready",
    "unknown operator",
])("hides the billing command for %s receipts", async (problem) => {
    const { items } = billingReview();
    if (problem === "duplicate") items[2] = { ...items[1], kind: "serving" };
    if (problem === "malformed") items[0].run_id = "bad-data";
    if (problem === "unrecognized") items[0].billing_status = "unknown";
    if (problem === "Go marked ready")
        Object.assign(items[0], { operator: "go" });
    if (problem === "unknown operator")
        Object.assign(items[2], { operator: "unknown" });
    await openBilling();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Couldn’t verify compute holds");
    await expect
        .element(button("Copy billing command"))
        .not.toBeInTheDocument();
    await expect.element(button("Copy review command")).not.toBeInTheDocument();
    await button("Refresh balances").click();
    await expect.element(button("Check AWS billing")).toBeVisible();
});

it("reviews earlier profiles separately even when the current allowance is clear", async () => {
    await page.viewport(320, 840);
    const { h, items } = billingReview(false, true);
    items[1].profile = "other";
    items[2].profile = "older";
    const clipboard = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
    await button("Review compute holds").click();
    await button("Review AWS by profile").click();
    await expect
        .element(
            page
                .getByRole("region", { name: "Compute holds" })
                .getByRole("status"),
        )
        .toHaveTextContent("2 of 3 stages on this page eligible");
    const url = new URL(h.calls.at(-1)!.path, "https://studio.example");
    expect(url.pathname).toBe("/v1/workspace-budget/aws-billing");
    expect(url.searchParams.get("group_by_profile")).toBe("true");
    expect(url.searchParams.has("profile")).toBe(false);
    expect(url.searchParams.get("limit")).toBe("50");
    const first = page.getByText("first", { exact: true });
    const other = page.getByText("other", { exact: true });
    await first.click();
    await button("Copy billing command").click();
    expect(clipboard).toHaveBeenLastCalledWith(
        "faraday managed aws-billing " + "a".repeat(32) + " training",
    );
    await other.click();
    await button("Copy review command").click();
    expect(clipboard).toHaveBeenLastCalledWith(
        "faraday managed settle-aws " +
            "b".repeat(32) +
            ":serving --request request.json --response response.json",
    );
    await page.getByText("older", { exact: true }).click();
    await expect
        .element(button("Copy billing command"))
        .not.toBeInTheDocument();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(320);
    await button("Hide AWS review").click();
    await expect.element(button("Review AWS by profile")).toBeVisible();
    expect(
        h.calls.every((c) => !c.options.method || c.options.method === "GET"),
    ).toBe(true);
});

it("drops a late all-profile response after selecting the current profile", async () => {
    const { h } = billingReview();
    const prior = h.route;
    const pending = deferred<Response>();
    h.route = async (p, opts) =>
        p.includes("group_by_profile=true") ? pending.wait() : prior(p, opts);
    await button("Review compute holds").click();
    await button("Review AWS by profile").click();
    await until(() => pending.requested);
    await page
        .getByLabelText("Filter compute holds by project or profile")
        .selectOptions("@first");
    await expect.element(button("Check AWS billing")).toBeVisible();
    pending.resolve(response(200, {}));
    await tick();
    await expect.element(button("Check AWS billing")).toBeVisible();
    await expect.element(page.getByRole("alert")).not.toBeInTheDocument();
    await expect
        .element(button("Copy billing command"))
        .not.toBeInTheDocument();
});

it.each(["project", "profile", "missing", "sum", "malformed"])(
    "stops a grouped billing review with inconsistent %s evidence",
    async (problem) => {
        const { items } = billingReview();
        if (problem === "project") items[1].project = "unexpected";
        if (problem === "profile") {
            items[1].profile = "previous";
            items[1].run_id = items[0].run_id;
        }
        if (problem === "missing") items.pop();
        if (problem === "sum") items[2].held_usd = "0.001000";
        if (problem === "malformed") items[2].held_usd = "2.000000.invalid";
        await button("Review compute holds").click();
        await button("Review AWS by profile").click();
        await expect
            .element(page.getByRole("alert"))
            .toHaveTextContent("Couldn’t verify compute holds");
        await expect
            .element(button("Copy billing command"))
            .not.toBeInTheDocument();
        await button("Back to holds").click();
        await expect.element(button("Review AWS by profile")).toBeVisible();
    },
);

const storagePath = "/v1/workspace-budget/storage";
const measured = {
    measured_at: "2026-12-21T12:00:00Z",
    files: 3,
    bytes: 2 ** 30 + 1,
    snapshots: { files: 1, bytes: 1 },
    datasets: { files: 1, bytes: 2 ** 29 },
    environments: { files: 0, bytes: 0 },
    checkpoints: { files: 1, bytes: 2 ** 29 },
    receipts: { files: 0, bytes: 0 },
    usd_per_gib_month: null,
    estimate_usd: null,
};

it("measures storage on demand and applies the amount only to the draft", async () => {
    await page.viewport(320, 760);
    const h = show("admin", { ...empty, archive_bytes: 2 ** 30 });
    await button("Set monthly budget").click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabelText("Monthly limit (USD)").fill("10");
    const reserve = dialog.getByLabelText("Monthly storage reserve (USD)");
    const archive = dialog.getByLabelText("Archive rate (USD per GiB-month)");
    await archive.fill("1");
    await expect.element(button("Measure storage")).toBeVisible();
    const reads = () => h.calls.filter((c) => c.path === storagePath);
    expect(reads()).toHaveLength(0);
    h.route = () => response(200, measured);
    await button("Measure storage").click();
    await expect.element(dialog.getByText("Private checkpoints")).toBeVisible();
    const rate = dialog.getByLabelText("Volume rate (USD per GiB-month)");
    await rate.fill("0.08");
    await expect.element(dialog.getByText("$0.080001 per month")).toBeVisible();
    await expect.element(reserve).toHaveValue("0");
    await button("Use estimate").click();
    await expect.element(reserve).toHaveValue("0.080001");
    await expect.element(archive).toHaveValue("1");
    await expect.element(dialog.getByText(/\$5.919999/)).toBeVisible();
    await reserve.fill("3");
    await expect.element(button("Use estimate")).not.toBeInTheDocument();
    await rate.fill("1e3");
    await expect
        .element(dialog.getByText(/Enter a positive volume rate/))
        .toBeVisible();
    await rate.fill("4");
    await expect.element(button("Use estimate")).toBeEnabled();
    expect(reads()).toHaveLength(1);
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        innerWidth,
    );
    h.route = () => response(409, { detail: "internal failure" });
    await button("Measure again").click();
    await expect.element(dialog.getByText(/Could not measure/)).toBeVisible();
    await expect
        .element(dialog.getByText("Private checkpoints"))
        .not.toBeInTheDocument();
    await expect.element(button("Use estimate")).not.toBeInTheDocument();
    await expect.element(reserve).toHaveValue("3");
    await button("Cancel").click();
    expect(h.calls.some((c) => c.options.method === "POST")).toBe(false);
});

it("rejects inconsistent byte totals and ignores measurements after closing", async () => {
    const h = show("admin", empty);
    await button("Set monthly budget").click();
    h.route = () => response(200, { ...measured, bytes: 1 });
    await button("Measure storage").click();
    await expect.element(page.getByText(/Could not measure/)).toBeVisible();
    const reply = deferred<Response>();
    h.route = () => reply.wait();
    await button("Measure storage").click();
    await until(() => reply.requested);
    await expect.element(button("Measuring…")).toBeDisabled();
    await button("Cancel").click();
    await button("Set monthly budget").click();
    reply.resolve(response(200, measured));
    await tick();
    await expect.element(button("Measure storage")).toBeEnabled();
    await expect
        .element(page.getByText("Private checkpoints"))
        .not.toBeInTheDocument();
});
const connected = {
    ...profile,
    execution: "aws-sagemaker",
    profile_sha256: "a".repeat(64),
    customer_compute: {
        owner: "customer",
        workspace: "home",
        provider: "aws",
        reference_suffix: "1234",
    },
} as const;

for (const [provider, title] of [
    ["aws", "Account"],
    ["azure", "Subscription"],
    ["gcp", "Project"],
    ["kubernetes", "Namespace"],
] as const) {
    it("copies a scoped read-only budget check for " + provider, async () => {
        await page.viewport(320, 780);
        const h = show("admin", {
            ...active,
            compute_profile: {
                ...connected,
                execution: provider === "aws" ? "aws-sagemaker" : "kubernetes",
                customer_compute: { ...connected.customer_compute, provider },
            },
        });
        const section = page.getByRole("region", { name: "Compute allowance" });
        await expect
            .element(section.getByText(new RegExp(title + " ending in 1234")))
            .toBeVisible();
        const writeText = vi
            .fn()
            .mockRejectedValueOnce(new Error("clipboard unavailable"))
            .mockResolvedValue(undefined);
        vi.stubGlobal("navigator", { clipboard: { writeText } });
        const command =
            "faraday managed workspace-budget --workspace home --profile-sha256 " +
            connected.profile_sha256;
        await button("Copy budget check").click();
        await expect.element(section.getByText(command)).toBeVisible();
        expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
            innerWidth,
        );
        await button("Copy budget check").click();
        expect(writeText).toHaveBeenLastCalledWith(command);
        await expect
            .element(section.getByText(command))
            .not.toBeInTheDocument();
        expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
    });
}

it("locks budget edits and copy when the compute account belongs elsewhere", async () => {
    show("admin", {
        ...active,
        compute_profile: {
            ...connected,
            customer_compute: {
                ...connected.customer_compute,
                workspace: "ws-0123456789abcdef",
            },
        },
    });
    await expect
        .element(page.getByText(/Couldn’t load the monthly budget/))
        .toBeVisible();
    await expect.element(button("Copy budget check")).not.toBeInTheDocument();
    await expect.element(button("Edit budget")).not.toBeInTheDocument();
});

it("pins the reviewed account and refuses to confirm a save on a replacement", async () => {
    const h = show("admin", { ...active, compute_profile: connected });
    await button("Edit budget").click();
    await expect
        .element(page.getByRole("dialog").getByText(/Account ending in 1234/))
        .toBeVisible();
    await page.getByLabelText("Monthly limit (USD)").fill("12");
    h.route = (_, opts) =>
        opts.method === "POST"
            ? response(409, {})
            : response(200, {
                  ...active,
                  revision: 5,
                  limit_usd: "12",
                  compute_profile: {
                      ...connected,
                      profile_sha256: "b".repeat(64),
                  },
              });
    await button("Save budget").click();
    await expect
        .element(page.getByText(/Compute account changed/))
        .toBeVisible();
    const writes = h.calls.filter((c) => c.options.method === "POST");
    expect(writes).toHaveLength(1);
    expect(
        JSON.parse(String(writes[0].options.body)).expected_profile_sha256,
    ).toBe(connected.profile_sha256);
    await expect.element(button("Keep editing")).not.toBeInTheDocument();
});
