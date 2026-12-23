import { expect, test } from "./fixtures.ts";
import type { Page } from "@playwright/test";
import { callApi, navigation, token, uniqueName, url } from "./helpers.ts";

// Billing returns and MCP links only read these workspaces. Share a pair
// per browser project so the suite stays below the operator's limit.
const name = uniqueName("billing");
const otherName = uniqueName("other");
let space: { id: string };
let other: { id: string };
test.beforeAll(async ({ request }) => {
    space = await callApi(request, "/v1/workspaces", { name });
    other = await callApi(request, "/v1/workspaces", { name: otherName });
});

async function blockTabStorage(page: Page) {
    await page.addInitScript(() => {
        Object.defineProperty(window, "sessionStorage", {
            get() {
                throw new DOMException("Storage blocked", "SecurityError");
            },
        });
    });
}

for (const blocked of [false, true]) {
    test(`a payment return stays in its workspace with tab storage ${blocked ? "blocked" : "enabled"}`, async ({
        page,
        baseURL,
    }) => {
        const origin = new URL(baseURL ?? "").origin;
        const prefix = "/w/" + space.id;
        const reads: string[] = [];
        let reportReads = 0;
        if (blocked) await blockTabStorage(page);
        let hasMethod = false;
        // Supply a company session and processor summary on the local token-only server.
        const home = { id: "studio-e2e" };
        for (const account of [space, home, other]) {
            const root = account === home ? "" : "/w/" + account.id;
            await page.route(origin + root + "/v1/**", (route) => {
                const req = route.request();
                const path = new URL(req.url()).pathname;
                if (path === root + "/v1/learning/reports") reportReads++;
                if (path === root + "/v1/session")
                    return route.fulfill({
                        json: {
                            method: "cloudflare_access",
                            email: "admin@example.com",
                            tenant: account.id,
                            role: "operator",
                            expires_at: Math.floor(Date.now() / 1000) + 3600,
                        },
                    });
                if (path === root + "/v1/billing")
                    return route.fulfill({
                        json: {
                            state: "linked",
                            has_contact: false,
                            has_payment_method: account === space && hasMethod,
                            credits: {},
                            invoices: [],
                            payments: [],
                        },
                    });
                if (path === root + "/v1/billing/contact")
                    return route.fulfill({
                        json: { admins: {}, member: null, revision: 0 },
                    });
                return route.continue({
                    headers: {
                        ...req.headers(),
                        authorization: "Bearer " + token,
                    },
                });
            });
        }
        page.on("request", (req) => {
            const path = new URL(req.url()).pathname;
            if (/\/v1\/(billing|workspace-budget|session)(\/|$)/.test(path))
                reads.push(path);
        });
        const link = url("/billing?workspace=" + space.id);
        await page.goto(link);
        await expect(
            page.getByRole("main").getByText(name, { exact: true }),
        ).toBeVisible();
        await expect(page.getByText("No payment method on file")).toBeVisible();
        await expect(page.locator("footer")).toContainText("Updated");
        await expect(
            page.getByRole("button", { name: "Add payment method" }),
        ).toBeVisible();
        await expect(page).toHaveURL(
            origin + (blocked ? link : url("/billing")),
        );
        hasMethod = true;
        await page.reload();
        await expect(
            page.getByRole("button", { name: "Replace payment method" }),
        ).toBeVisible();
        expect(
            reads.filter((path) => path === prefix + "/v1/billing"),
        ).toHaveLength(2);
        expect(reads.filter((path) => !path.startsWith(prefix + "/"))).toEqual(
            [],
        );

        reads.length = 0;
        const button = (label: string) =>
            page.getByRole("button", { name: label, exact: true });
        await button("Workspaces · " + name).click();
        await expect(button("People in " + home.id)).toBeVisible();
        await button("Open " + home.id).click();
        await expect(button("Add payment method")).toBeVisible();
        await expect(page).toHaveURL(
            origin + url(blocked ? "/billing?workspace=home" : "/billing"),
        );
        expect(reads).toContain("/v1/billing");
        reads.length = 0;
        await button("Workspaces · " + home.id).click();
        await expect(button("People in " + otherName)).toBeVisible();
        await button("Open " + otherName).click();
        await expect(button("Add payment method")).toBeVisible();
        await page.reload();
        await expect(
            page.getByRole("main").getByText(otherName, { exact: true }),
        ).toBeVisible();
        await expect(button("Add payment method")).toBeVisible();
        expect(
            reads.filter((path) => !path.startsWith("/w/" + other.id + "/")),
        ).toEqual([]);
        expect(reportReads).toBe(0);
        await page.getByRole("button", { name: "Search workspace" }).click();
        const palette = page.getByRole("dialog", { name: "Search workspace" });
        await expect(palette).toBeVisible();
        await expect.poll(() => reportReads).toBe(1);
        await expect(palette.getByRole("status")).toHaveCount(0);
        await page.keyboard.press("Escape");
        await expect(palette).toBeHidden();
        await expect(button("Add payment method")).toBeVisible();
        expect(
            reads.filter((path) => !path.startsWith("/w/" + other.id + "/")),
        ).toEqual([]);
    });

    test(`MCP opens data and keeps evaluations in the same project with storage ${blocked ? "blocked" : "enabled"}`, async ({
        page,
        baseURL,
    }) => {
        const prefix = "/w/" + space.id;
        const reads: string[] = [];
        const trainingWrites: string[] = [];
        const origin = new URL(baseURL ?? "").origin;
        if (blocked) await blockTabStorage(page);

        // Only the login is simulated. The test operator serves the workspace, datasets and evaluations.
        await page.route(origin + "/**/v1/**", async (route) => {
            const request = route.request();
            const path = new URL(request.url()).pathname;
            if (!path.startsWith("/v1/workspaces")) reads.push(path);
            if (
                path.includes("/v1/managed-runs") &&
                request.method() === "POST"
            ) {
                trainingWrites.push(path);
                return route.abort();
            }
            if (path === prefix + "/v1/session")
                return route.fulfill({
                    json: {
                        method: "cloudflare_access",
                        tenant: space.id,
                        email: "operator@example.com",
                        role: "operator",
                        expires_at: Math.floor(Date.now() / 1000) + 3600,
                    },
                });
            return route.continue({
                headers: {
                    ...request.headers(),
                    authorization: "Bearer " + token,
                },
            });
        });

        const scope = "workspace=" + space.id;
        await page.goto(url("/data?" + scope + "&from=mcp"));
        const project = page.getByRole("button", {
            name: "Workspaces · " + name,
        });
        await expect(project).toBeAttached();
        await expect(page).toHaveURL(
            origin + url("/data?" + (blocked ? scope + "&" : "") + "from=mcp"),
        );
        expect(reads[0]).toBe(prefix + "/v1/session");
        const nav = await navigation(page);
        await nav
            .getByRole("link", { name: "Evaluations", exact: true })
            .click();
        await expect(page).toHaveURL(
            origin + url("/evals" + (blocked ? "?" + scope : "")),
        );
        await page.reload();
        await expect(project).toBeAttached();
        await expect(
            page.getByRole("button", { name: "Generate data", exact: true }),
        ).toBeVisible();
        expect(reads.filter((path) => path.endsWith("/session"))).toEqual([
            prefix + "/v1/session",
            prefix + "/v1/session",
        ]);
        // Keep the workspace on a review link through reload. A fragment
        // alone may never trigger a training preview or a launch.
        const review = url("/training?" + scope + "#review=e30");
        const panel = page.getByRole("region", { name: "Training review" });
        await page.goto(review);
        await expect(panel).toBeVisible();
        await expect(page).toHaveURL(origin + review);
        await page.reload();
        await expect(panel).toBeVisible();
        await expect(page).toHaveURL(origin + review);
        expect(trainingWrites).toEqual([]);
        expect(reads.filter((path) => !path.startsWith(prefix + "/"))).toEqual(
            [],
        );
    });
}
