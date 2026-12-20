import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("review workspace and project holds through to a request without changing a charge", async ({
    page,
}) => {
    const failed = {
        request_id: "f72d3da5-eaa5-4981-891b-183fde1bb3c9",
        project: "orders",
        budget: "weekly",
        endpoint: "order-review",
        status: "failed",
        started_at: "2026-10-30T11:00:00Z",
        held_usd: "0.100001",
        review_required: true,
    };
    const success = Array.from({ length: 10 }, (_, i) => ({
        ...failed,
        project: "support",
        budget: "chat",
        endpoint: "answers",
        request_id: i + "72d3da5-eaa5-4981-891b-183fde1bb3c9",
        status: "completed",
        held_usd: "0.1",
        review_required: false,
    }));
    const usage = (held_usd: string) => ({
        inference: { held_usd, recorded_usd: "0" },
    });
    const ledger = {
        revision: 0,
        period_start: "2026-12-01",
        next_reset: "2027-01-01",
        reset_day: 1,
        projects: [],
        storage_reserve_usd: "0",
        held_usd: "1.100001",
        recorded_usd: "0",
        usage: usage("1.100001"),
        project_usage: [
            ["support", "1"],
            ["orders", "0.100001"],
        ].map(([project, held_usd]) => ({
            project,
            held_usd,
            recorded_usd: "0",
            active_compute_held_usd: "0",
            finished_compute_held_usd: "0",
            usage: usage(held_usd),
        })),
    };
    const writes: string[] = [];
    let reads = 0;
    await page.route(
        /\/v1\/(?:workspace-budget|inference\/requests\/)/,
        async (route) => {
            const req = route.request();
            const { pathname, searchParams: p } = new URL(req.url());
            if (req.method() !== "GET") {
                writes.push(pathname);
                return route.abort();
            }
            if (pathname === "/v1/workspace-budget")
                return route.fulfill({ json: ledger });
            if (pathname === "/v1/inference/requests/" + failed.request_id)
                return route.fulfill({
                    json: {
                        id: failed.request_id,
                        endpoint: failed.endpoint,
                        status: "failed",
                        started_at: failed.started_at,
                        budget: {
                            name: failed.budget,
                            held_usd: failed.held_usd,
                            recorded_charge_usd: null,
                            review_required: true,
                        },
                    },
                });
            if (pathname !== "/v1/workspace-budget/request-holds")
                return route.continue();
            reads++;
            const project = p.get("project"),
                status = p.get("status");
            const after = Number(p.get("after"));
            const rows = [...success, failed].filter(
                (r) => !project || r.project === project,
            );
            const selected = rows.filter((r) => !status || r.status === status);
            const amount = (entries: typeof rows) => ({
                count: entries.length,
                held_usd: entries
                    .reduce((t, r) => t + Number(r.held_usd), 0)
                    .toFixed(6),
            });
            return route.fulfill({
                json: {
                    project,
                    status,
                    total: amount(rows),
                    by_status: Object.fromEntries(
                        ["completed", "pending", "failed", "unknown"].map(
                            (s) => [
                                s,
                                amount(rows.filter((r) => r.status === s)),
                            ],
                        ),
                    ),
                    items: selected.slice(after, after + 10),
                    next_after:
                        selected.length > after + 10 ? after + 10 : null,
                },
            });
        },
    );
    await openConnected(page, "/budgets");
    const section = page.getByRole("region", { name: "Request holds" });
    const open = section.getByRole("button", { name: "Review request holds" });
    await expect(open).toBeVisible();
    expect(reads).toBe(0);
    await open.press("Enter");
    await expect(section.getByRole("listitem")).toHaveCount(10);
    await section.getByRole("button", { name: "Next holds" }).click();
    await expect(section.getByText("Page 2")).toBeVisible();
    await expect(section.getByText("Over reserve")).toBeVisible();
    await section.getByRole("button", { name: "Previous holds" }).click();
    await expect(section.getByText("Page 1")).toBeVisible();
    const filtered = section.getByRole("button", {
        name: /failed.*1.*0\.100001/i,
    });
    await filtered.press("Enter");
    await expect(section.getByRole("listitem")).toHaveCount(1);
    await expect(filtered).toBeFocused();
    await section.getByRole("combobox").selectOption("orders");
    await expect(
        section.getByRole("button", { name: /All.*1.*0\.100001/ }),
    ).toHaveAttribute("aria-pressed", "true");
    const row = section.getByRole("button", {
        name: /order-review.*Open request/,
    });
    await row.press("Enter");
    const dialog = page.getByRole("dialog", { name: /Request f72d3da5/ });
    await expect(dialog.getByText("Charge review")).toBeVisible();
    await expect(dialog).toContainText("weekly");
    await expect(dialog).toContainText("$0.100001");
    await page.keyboard.press("Escape");
    await expect(row).toBeFocused();
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
        ),
    ).toBe(true);
    expect(writes).toEqual([]);
});
