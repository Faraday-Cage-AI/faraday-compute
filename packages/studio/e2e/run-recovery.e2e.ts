import {
    managedRun,
    runId,
    sagemakerCatalog,
} from "../src/lib/features/training/testing/fixtures.ts";
import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("the run list and an interrupted detail respect separate waits and never resubmit", async ({
    page,
}) => {
    const writes: string[] = [];
    const run = managedRun("training");
    let lists = 0;
    let catalogs = 0;
    let reads = 0;
    const root = "/v1/managed-runs";
    await page.route("**/v1/managed-runs**", (route) => {
        const request = route.request();
        const path = new URL(request.url()).pathname;
        if (request.method() !== "GET") {
            writes.push(path);
            return route.abort();
        }
        if (path === root) {
            lists++;
            return route.fulfill({ json: { items: [run] } });
        }
        if (path === root + "/catalog") {
            if (++catalogs === 1)
                return route.fulfill({
                    status: 502,
                    headers: { "Retry-After": "60" },
                });
            return route.fulfill({ json: sagemakerCatalog() });
        }
        if (path === root + "/" + runId) {
            if (++reads === 1)
                return route.fulfill({
                    status: 503,
                    headers: { "Retry-After": "17" },
                });
            return route.fulfill({ json: managedRun("stopped", 2) });
        }
        if (path.endsWith("/metrics"))
            return route.fulfill({
                json: { run_id: runId, run_revision: 2, state: "not_reported" },
            });
        return route.continue();
    });
    await page.clock.install();
    await openConnected(page, "/training");
    // Allow sign-in and its dialog transition to finish before pausing timers.
    await page.clock.pauseAt((await page.evaluate(() => Date.now())) + 500);
    try {
        const retry = page.getByRole("button", {
            name: "Refresh training runs",
        });
        await expect(page.getByText(/Retrying in 60 seconds/)).toBeVisible();
        await expect(retry).toBeDisabled();
        await page.clock.fastForward(50000);
        expect([lists, catalogs]).toEqual([1, 1]);
        await page.clock.fastForward(10000);
        await expect(retry).toBeEnabled();
        // The same host serves Studio assets. The first click during a
        // restart must still open the saved run with the gateway offline.
        await page.route("**/studio/_app/**", (route) =>
            route.fulfill({ status: 502, headers: { "Retry-After": "17" } }),
        );
        await page.getByRole("button", { name: "first-run" }).click();
        const dialog = page.getByRole("dialog", { name: "first-run" });
        await expect(dialog.getByText(/Retrying in 17 seconds/)).toBeVisible();
        await expect(
            dialog.getByText("Showing the last saved run."),
        ).toBeVisible();
        await page.clock.fastForward(16000);
        expect(reads).toBe(1);
        await page.clock.fastForward(1000);
        await expect(dialog.getByText(/Retrying in/)).toHaveCount(0);
        await expect(
            dialog
                .getByRole("region", { name: "Status" })
                .getByText("Stopped", { exact: true }),
        ).toBeVisible();
        expect([lists, catalogs, reads]).toEqual([2, 2, 2]);
        expect(writes).toEqual([]);
    } finally {
        await page.clock.resume();
    }
});
