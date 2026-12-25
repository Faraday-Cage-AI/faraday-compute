import {
    managedRun,
    sagemakerCatalog,
} from "../src/lib/features/training/testing/fixtures.ts";
import { expect, test } from "./fixtures.ts";
import { navigation, openConnected } from "./helpers.ts";

test("an admin can review a hold by keyboard and return to the same receipt", async ({
    page,
}) => {
    const saved = managedRun("stopped");
    const runs = ["a", "b"].map((letter, i) => ({
        ...saved,
        id: letter.repeat(32),
        request: { ...saved.request, name: "Order review" },
        created_at: `2026-12-1${i}T15:15:00Z`,
        compute: [
            {
                stage: "training",
                held_usd: "0",
                reserved_usd: "1.50",
                recorded_charge_usd: i ? "0.13" : "0.18",
            },
            {
                stage: "serving",
                held_usd: "1.25",
                reserved_usd: "1.25",
                recorded_charge_usd: null,
            },
        ],
    }));
    const profile = {
        name: "aws-pilot",
        project: "orders",
        limit_usd: "4.00",
        available_usd: "1.19",
        recorded_charges_usd: "0.31",
        held_usd: "2.50",
        finished_held_usd: "2.50",
    };
    const catalog = sagemakerCatalog({
        compute_allowance: { ...profile, active_runs: 0, max_active_runs: 1 },
        compute_holds: {
            active_usd: "0",
            finished: {
                run_count: 2,
                total_usd: "2.50",
                serving_usd: "2.50",
                training_usd: "0",
                items: runs.map((r) => ({ run_id: r.id, held_usd: "1.25" })),
            },
        },
    });
    const writes: string[] = [];
    await page.route(
        /\/v1\/(?:managed-runs|workspace-budget)/,
        async (route) => {
            const request = route.request();
            const path = new URL(request.url()).pathname;
            if (request.method() !== "GET") {
                writes.push(path);
                return route.abort();
            }
            if (path === "/v1/workspace-budget")
                return route.fulfill({
                    json: {
                        revision: 0,
                        reset_day: 1,
                        period_start: "2026-12-01",
                        next_reset: "2027-01-01",
                        recorded_usd: "0.31",
                        held_usd: "2.50",
                        storage_reserve_usd: "0",
                        projects: [],
                        usage: {
                            serving: { recorded_usd: "0", held_usd: "2.50" },
                            training: { recorded_usd: "0.31", held_usd: "0" },
                        },
                        compute_profile: profile,
                    },
                });
            if (path === "/v1/managed-runs/catalog")
                return route.fulfill({ json: catalog });
            if (path === "/v1/managed-runs")
                return route.fulfill({ json: { items: runs } });
            const run = runs.find((r) => path === "/v1/managed-runs/" + r.id);
            if (run) return route.fulfill({ json: run });
            return route.continue();
        },
    );

    await openConnected(page, "/training");
    const budget = page.getByRole("group", { name: "Compute budget" });
    await expect(budget).toBeVisible();
    await expect(budget.getByRole("list")).toBeHidden();
    await page.getByRole("tab", { name: /Recorded/ }).click();
    await (
        await navigation(page)
    )
        .getByRole("link", { name: "Budgets", exact: true })
        .click();
    const review = page.getByRole("link", { name: "Review in Training" });
    await review.press("Enter");
    const receipts = budget.getByRole("button", {
        name: /View receipt for Order review.*Serving/,
    });
    await expect(receipts).toHaveCount(2);
    expect(new Set(await receipts.allTextContents()).size).toBe(2);
    await expect(budget).not.toContainText(/[0-9a-f]{10}/);
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
    ).toBe(true);
    const second = receipts.nth(1);
    await second.press("Enter");
    const dialog = page.getByRole("dialog", { name: "Order review" });
    const charges = dialog.getByRole("table", { name: "Compute charges" });
    await expect(charges).toBeInViewport();
    await expect(charges).toContainText("$0.13");
    await expect(charges).toContainText("Unrecorded");
    await expect(dialog.getByText(runs[1].id, { exact: true })).toBeHidden();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(second).toBeFocused();
    expect(writes).toEqual([]);
});

test("inspect older compute outside Training history and narrow to the current profile", async ({
    page,
}) => {
    const saved = managedRun("stopped");
    const old = {
        ...saved,
        id: "a".repeat(32),
        request: { ...saved.request, name: "Earlier run" },
        compute: [
            {
                stage: "serving",
                held_usd: "1.25",
                reserved_usd: "1.25",
                recorded_charge_usd: null,
            },
        ],
    };
    const first = {
        created_at: "2026-10-10T10:00:00Z",
        project: "orders",
        profile: "previous",
        run_id: old.id,
        status: "needs_evidence",
        kind: "serving",
        held_usd: "1.25",
    };
    const rows = [
        ...Array.from({ length: 10 }, (_, i) => ({
            ...first,
            profile: "current",
            run_id: i + "b".repeat(31),
            kind: "training",
            status: "active",
            held_usd: "0.1",
        })),
        first,
    ];
    const balances = {
        held_usd: "2.25",
        recorded_usd: "0",
        active_compute_held_usd: "1",
        finished_compute_held_usd: "1.25",
        usage: {
            training: { recorded_usd: "0", held_usd: "1" },
            serving: { recorded_usd: "0", held_usd: "1.25" },
        },
    };
    const profile = {
        name: "current",
        project: "orders",
        limit_usd: "4.00",
        available_usd: "3.00",
        recorded_charges_usd: "0",
        held_usd: "1",
        finished_held_usd: "0",
    };
    const writes: string[] = [];
    let reads = 0;
    await page.route(
        /\/v1\/(?:managed-runs|workspace-budget)/,
        async (route) => {
            const request = route.request();
            const { pathname, searchParams } = new URL(request.url());
            if (request.method() !== "GET") {
                writes.push(pathname);
                return route.abort();
            }
            if (pathname === "/v1/workspace-budget")
                return route.fulfill({
                    json: {
                        revision: 0,
                        reset_day: 1,
                        period_start: "2026-12-01",
                        next_reset: "2027-01-01",
                        storage_reserve_usd: "0",
                        projects: [],
                        ...balances,
                        project_usage: [{ ...balances, project: "orders" }],
                        compute_profile: profile,
                    },
                });
            const review = pathname === "/v1/workspace-budget/aws-billing";
            if (pathname === "/v1/workspace-budget/compute-holds" || review) {
                reads++;
                const project = searchParams.get("project");
                const current = searchParams.get("profile");
                const status = searchParams.get("status");
                const after = Number(searchParams.get("after"));
                const limit = Number(searchParams.get("limit"));
                if (review) {
                    expect(searchParams.get("group_by_profile")).toBe("true");
                    expect(current).toBeNull();
                    expect(project).toBe("orders");
                    expect(status).toBe("needs_evidence");
                }
                const matches = rows.filter(
                    (r) =>
                        (!current || current === r.profile) &&
                        (!project || project === r.project),
                );
                const filtered = matches.filter(
                    (r) => !status || status === r.status,
                );
                const sum = (items: typeof rows) => ({
                    count: items.length,
                    held_usd: items
                        .reduce((n, row) => n + Number(row.held_usd), 0)
                        .toFixed(6),
                });
                return route.fulfill({
                    json: {
                        project,
                        profile: current,
                        status,
                        total: sum(matches),
                        by_status: Object.fromEntries(
                            ["active", "needs_cleanup", "needs_evidence"].map(
                                (k) => [
                                    k,
                                    sum(matches.filter((r) => r.status === k)),
                                ],
                            ),
                        ),
                        items: filtered
                            .slice(after, after + limit)
                            .map((row) =>
                                review
                                    ? {
                                          ...row,
                                          billing_status:
                                              row === first
                                                  ? "ready"
                                                  : "pending",
                                      }
                                    : row,
                            ),
                        next_after:
                            filtered.length > after + limit
                                ? after + limit
                                : null,
                    },
                });
            }
            if (pathname === "/v1/managed-runs")
                return route.fulfill({ json: { items: [] } });
            if (pathname === "/v1/managed-runs/" + old.id)
                return route.fulfill({ json: old });
            return route.continue();
        },
    );

    await openConnected(page, "/budgets");
    const section = page.getByRole("region", { name: "Compute holds" });
    const open = section.getByRole("button", { name: "Review compute holds" });
    await expect(open).toBeVisible();
    expect(reads).toBe(0);
    await open.press("Enter");
    await expect(section.getByRole("listitem")).toHaveCount(10);
    await section.getByRole("button", { name: "Next holds" }).click();
    const row = section.getByRole("button", { name: /GPU serving.*Open run/ });
    await row.press("Enter");
    const dialog = page.getByRole("dialog", { name: "Earlier run" });
    const charges = dialog.getByRole("table", { name: "Compute charges" });
    await expect(charges).toBeInViewport();
    await expect(charges).toContainText("$1.25");
    await page.keyboard.press("Escape");
    await expect(row).toBeFocused();
    await expect(section.getByText("Page 2")).toBeVisible();
    const select = section.getByRole("combobox");
    await select.selectOption({ label: "Current profile · current" });
    await expect(section.getByRole("listitem")).toHaveCount(10);
    await expect(row).toBeHidden();
    await expect(
        section.getByRole("button", { name: "Next holds" }),
    ).toBeHidden();
    await select.selectOption("orders");
    await section
        .getByRole("button", { name: /Check charge.*1.*1\.25/ })
        .click();
    await expect(row).toBeVisible();
    await expect(section.getByRole("listitem")).toHaveCount(1);
    await section
        .getByRole("button", { name: "Review AWS by profile" })
        .click();
    await section
        .locator("summary")
        .filter({ hasText: "previous" })
        .press("Enter");
    await section.getByText("Show command and review steps").click();
    await expect(section.getByText(/^faraday managed aws-billing /)).toHaveText(
        `faraday managed aws-billing ${old.id} serving`,
    );
    await expect(section.getByText(/^faraday managed settle-aws/)).toHaveText(
        `faraday managed settle-aws ${old.id}:serving --request request.json --response response.json`,
    );
    await row.click();
    await expect(charges).toBeInViewport();
    await page.keyboard.press("Escape");
    await expect(row).toBeFocused();
    await select.selectOption({ label: "All projects" });
    await expect(section.getByRole("listitem")).toHaveCount(10);
    await expect(section.getByText("Copy billing command")).toHaveCount(0);
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
        ),
    ).toBe(true);
    expect(writes).toEqual([]);
});
