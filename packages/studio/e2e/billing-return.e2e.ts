import { expect, test } from "./fixtures.ts";
import { callApi, token, uniqueName, url } from "./helpers.ts";

// These tests only read the workspaces. Share a pair per browser project
// so the full suite stays below the operator's installation limit.
const name = uniqueName("billing");
const otherName = uniqueName("other");
let space: { id: string };
let other: { id: string };
test.beforeAll(async ({ request }) => {
    space = await callApi(request, "/v1/workspaces", { name });
    other = await callApi(request, "/v1/workspaces", { name: otherName });
});

for (const blocked of [false, true]) {
    test(`a payment return stays in its workspace with tab storage ${blocked ? "blocked" : "enabled"}`, async ({
        page,
        baseURL,
    }) => {
        const origin = new URL(baseURL ?? "").origin;
        const prefix = "/w/" + space.id;
        const reads: string[] = [];
        let reportReads = 0;
        if (blocked)
            await page.addInitScript(() => {
                Object.defineProperty(window, "sessionStorage", {
                    get() {
                        throw new DOMException(
                            "Storage blocked",
                            "SecurityError",
                        );
                    },
                });
            });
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
}
