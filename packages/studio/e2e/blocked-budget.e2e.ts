import {
    managedRun,
    sagemakerCatalog,
} from "../src/lib/features/training/testing/fixtures.ts";
import { expect, test } from "./fixtures.ts";
import { callApi, token, uniqueName, url } from "./helpers.ts";

test("a compute shortfall opens only the linked workspace's current profile and both stage receipts", async ({
    page,
    request,
    baseURL,
}) => {
    const space = await callApi<{ id: string }>(request, "/v1/workspaces", {
        name: uniqueName("holds"),
    });
    const origin = new URL(baseURL ?? "").origin;
    const prefix = "/w/" + space.id;
    const run = managedRun("evaluation_failed", 7);
    const stages = ["training", "serving"];
    const zero = { count: 0, held_usd: "0" };
    const total = { count: 2, held_usd: "2.5" };
    const profiles: (string | null)[] = [];
    const writes: string[] = [];
    const current = "active-compute";
    const usage = {
        instance: "ml.g5.xlarge",
        seconds: 255,
        hourly_usd: "1.408",
        estimated_usd: "0.099733",
    };
    // Authenticate in the real secondary workspace. Only the two-stage receipt and
    // budget responses are synthetic. Never send the token off the local origin.
    await page.context().route(origin + prefix + "/v1/**", async (route) => {
        const req = route.request();
        const u = new URL(req.url());
        const path = u.pathname.slice(prefix.length);
        if (req.method() !== "GET") {
            writes.push(path);
            return route.abort();
        }
        if (path === "/v1/session")
            return route.fulfill({
                json: {
                    method: "cloudflare_access",
                    email: "admin@example.com",
                    tenant: space.id,
                    role: "operator",
                    expires_at: Math.floor(Date.now() / 1000) + 3600,
                },
            });
        if (path === "/v1/managed-runs/catalog")
            return route.fulfill({
                json: sagemakerCatalog({
                    project: "orders",
                    customer_uploads: true,
                    synthetic_only: false,
                    save_after_evaluation: true,
                    training_options: [{ method: "sft", models: ["qwen"] }],
                    minimum_text_compute_usd: "1.665500",
                    compute_allowance: {
                        available_usd: "0.5",
                        active_runs: 0,
                        max_active_runs: 1,
                    },
                    compute_holds: {
                        active_usd: "0",
                        finished: {
                            run_count: 1,
                            training_usd: "1.25",
                            serving_usd: "1.25",
                            total_usd: "2.5",
                            items: [{ run_id: run.id, held_usd: "2.5" }],
                        },
                    },
                }),
            });
        if (path === "/v1/workspace-budget")
            return route.fulfill({
                json: {
                    revision: 0,
                    reset_day: 1,
                    period_start: "2026-12-01",
                    next_reset: "2027-01-01",
                    storage_reserve_usd: "0",
                    projects: [],
                    recorded_usd: "0",
                    held_usd: "3.5",
                    active_compute_held_usd: "0",
                    finished_compute_held_usd: "3.5",
                    usage: {
                        training: { recorded_usd: "0", held_usd: "1.25" },
                        serving: { recorded_usd: "0", held_usd: "2.25" },
                    },
                    compute_profile: {
                        name: current,
                        project: "orders",
                        held_usd: "2.5",
                        finished_held_usd: "2.5",
                        recorded_charges_usd: "0",
                        available_usd: "0.5",
                        limit_usd: "3",
                    },
                },
            });
        if (path === "/v1/workspace-budget/compute-holds") {
            profiles.push(u.searchParams.get("profile"));
            return route.fulfill({
                json: {
                    project: null,
                    profile: current,
                    status: null,
                    total,
                    by_status: {
                        active: zero,
                        needs_cleanup: zero,
                        needs_evidence: total,
                    },
                    items: stages.map((kind) => ({
                        kind,
                        profile: current,
                        project: "orders",
                        run_id: run.id,
                        status: "needs_evidence",
                        held_usd: "1.25",
                        created_at: run.created_at,
                    })),
                    next_after: null,
                },
            });
        }
        if (path === "/v1/managed-runs/" + run.id)
            return route.fulfill({
                json: {
                    ...run,
                    compute: stages.map((stage) => ({
                        stage,
                        held_usd: "1.25",
                        reserved_usd: "1.25",
                        recorded_charge_usd: null,
                    })),
                    compute_estimates: { training: usage, serving: usage },
                },
            });
        return route.continue({
            headers: { ...req.headers(), authorization: "Bearer " + token },
        });
    });
    // A URL cannot select another profile. A duplicate action must not open the report.
    const target = url("/budgets?workspace=" + space.id + "&review=compute");
    await page.goto(target + "&review=compute");
    const section = page.getByRole("region", { name: "Compute holds" });
    await expect(
        section.getByRole("button", { name: "Review compute holds" }),
    ).toBeVisible();
    expect(profiles).toEqual([]);
    // The originating tab remembers the workspace. A separate tab has no saved
    // workspace and must resolve the link before loading any held balances.
    await page.goto(url("/data"));
    await page
        .getByRole("button", { name: "Upload and train", exact: true })
        .click();
    const warning = page.getByRole("complementary", {
        name: "Training budget",
    });
    await expect(warning).toContainText("Compute allowance short by $1.1655");
    await expect(warning).toContainText("Review holds from finished runs");
    const link = warning.getByRole("link", {
        name: "Review holds in a new tab",
    });
    await expect(link).toHaveAttribute("href", target);
    const next = page.context().waitForEvent("page");
    await link.click();
    const review = await next;
    await expect(
        review.getByRole("list", { name: "Held stages" }).getByRole("listitem"),
    ).toHaveCount(2);
    expect(await review.evaluate(() => window.opener === null)).toBe(true);
    expect(
        await review.evaluate(() =>
            sessionStorage.getItem("faraday.studio.workspace"),
        ),
    ).toBe(space.id);
    await review.close();
    await expect(warning).toBeVisible();
    await page.goto(target + "&profile=previous");
    await expect(section.getByRole("combobox")).toHaveValue("@" + current);
    const rows = section.getByRole("list", { name: "Held stages" });
    await expect(rows.getByRole("listitem")).toHaveCount(2);
    await expect(section).toBeInViewport();
    await rows.getByRole("button", { name: /Training.*Open run/ }).click();
    const detail = page.getByRole("dialog");
    await detail.getByText("Check AWS billing").click();
    await expect(
        detail.getByText("faraday managed aws-billing " + run.id + " both"),
    ).toBeVisible();
    expect(
        await detail.evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(1);
    expect(profiles.length).toBeGreaterThan(0);
    expect(profiles.every((name) => name === current)).toBe(true);
    expect(writes).toEqual([]);
});
