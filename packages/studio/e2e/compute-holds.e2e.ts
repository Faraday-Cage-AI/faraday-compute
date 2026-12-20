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
