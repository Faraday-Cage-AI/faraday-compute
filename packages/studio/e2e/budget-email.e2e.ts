import { expect, test } from "./fixtures.ts";
import { callApi, token, uniqueName, url } from "./helpers.ts";

test("a budget email opens only its workspace and stays there on reload", async ({
    page,
    request,
    baseURL,
}) => {
    const space = await callApi<{ id: string }>(request, "/v1/workspaces", {
        name: uniqueName("alerts"),
    });
    const origin = new URL(baseURL ?? "").origin;
    const prefix = "/w/" + space.id;
    const reads: string[] = [];
    let reports = 0;
    let leaving = false;
    let release!: () => void;
    const delayed = new Promise<void>((resolve) => {
        release = resolve;
    });
    // The test operator runs in token mode. Supply a company session for
    // Studio and forward its scoped reads to the real local workspace.
    await page.route(origin + prefix + "/v1/**", async (route) => {
        const req = route.request();
        const path = new URL(req.url()).pathname;
        if (path === prefix + "/v1/learning/reports") {
            reports++;
            if (!leaving)
                return route.fulfill({
                    status: 503,
                    json: { detail: "Reports unavailable" },
                });
            await delayed;
        }
        if (path === prefix + "/v1/session")
            return route.fulfill({
                json: {
                    method: "cloudflare_access",
                    email: "admin@example.com",
                    tenant: space.id,
                    role: "operator",
                    expires_at: Math.floor(Date.now() / 1000) + 3600,
                },
            });
        if (path === prefix + "/v1/workspace-budget/email")
            return route.fulfill({
                json: { available: true, enabled: true, revision: 1 },
            });
        return route.continue({
            headers: { ...req.headers(), authorization: "Bearer " + token },
        });
    });
    page.on("request", (req) => {
        const path = new URL(req.url()).pathname;
        if (path.endsWith("/v1/workspace-budget")) reads.push(path);
    });
    await page.goto(url("/budgets?workspace=" + space.id));
    const toggle = page.getByRole("button", { name: "Turn off budget emails" });
    await expect(toggle).toBeVisible();
    await expect(page).toHaveURL(origin + url("/budgets"));
    await page.reload();
    await expect(toggle).toBeVisible();
    expect(reports).toBe(0);
    expect(reads.length).toBeGreaterThanOrEqual(2);
    expect(new Set(reads)).toEqual(new Set([prefix + "/v1/workspace-budget"]));

    // Normal pages must not show empty data while the rest of the workspace loads.
    const layout = page.getByRole("group", { name: "Workspace layout" });
    leaving = true;
    try {
        await page.getByRole("link", { name: "Back to overview" }).click();
        await expect.poll(() => reports).toBe(1);
        await expect(
            page.getByText("Opening your workspace", { exact: true }),
        ).toBeVisible();
        await expect(layout).toHaveCount(0);
    } finally {
        release();
    }
    await expect(layout).toBeVisible();
});
