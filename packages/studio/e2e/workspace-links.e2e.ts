import { expect, test } from "./fixtures.ts";
import { callApi, navigation, token, uniqueName, url } from "./helpers.ts";

const name = uniqueName("handoff");
let space: { id: string };
test.beforeAll(async ({ request }) => {
    space = await callApi(request, "/v1/workspaces", { name });
});

for (const blocked of [false, true]) {
    test(`MCP opens data and keeps evaluations in the same project with storage ${blocked ? "blocked" : "enabled"}`, async ({
        page,
        baseURL,
    }) => {
        const prefix = "/w/" + space.id;
        const reads: string[] = [];
        const origin = new URL(baseURL ?? "").origin;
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

        // Only the login is simulated. The test operator serves the workspace, datasets and evaluations.
        await page.route(origin + "/**/v1/**", async (route) => {
            const request = route.request();
            const path = new URL(request.url()).pathname;
            if (!path.startsWith("/v1/workspaces")) reads.push(path);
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
        expect(reads.filter((path) => !path.startsWith(prefix + "/"))).toEqual(
            [],
        );
    });
}
