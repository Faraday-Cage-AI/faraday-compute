import {
    managedRun,
    runId,
    sagemakerCatalog,
} from "../src/lib/features/training/testing/fixtures.ts";
import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("finds a run beyond the latest 100 by ID without resubmitting it", async ({
    page,
}) => {
    const old = managedRun("stopped");
    const items = Array.from({ length: 100 }, (_, i) => ({
        ...old,
        id: (i + 1).toString(16).padStart(32, "0"),
        created_at: "2026-12-10T00:00:00Z",
        request: { ...old.request, name: "new-run-" + i },
    }));
    const reads: string[] = [];
    const writes: string[] = [];
    await page.route("**/v1/managed-runs**", (route) => {
        const request = route.request();
        const path = new URL(request.url()).pathname;
        if (request.method() !== "GET") {
            writes.push(path);
            return route.abort();
        }
        if (path === "/v1/managed-runs")
            return route.fulfill({ json: { items } });
        if (path === "/v1/managed-runs/catalog")
            return route.fulfill({ json: sagemakerCatalog() });
        if (path === "/v1/managed-runs/" + runId) {
            reads.push(path);
            return route.fulfill({ json: old });
        }
        return route.continue();
    });
    await openConnected(page, "/training");
    const search = page.getByRole("searchbox", { name: "Search runs" });
    const lookup = "Look up run by ID";
    const detail = page.getByRole("dialog", { name: "first-run" });
    await search.fill("AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA");
    const action = page.getByRole("button", { name: lookup });
    await expect(action).toBeVisible();
    expect(reads).toHaveLength(0);
    await action.click();
    await expect(detail).toBeVisible();
    await expect(detail.getByText("No export", { exact: true })).toBeVisible();
    await expect(detail.getByText("No result", { exact: true })).toHaveCount(2);
    await page.keyboard.press("Escape");
    await expect(detail).toBeHidden();
    await search.clear();
    await expect(page.getByText(/Latest 100 loaded/)).toBeVisible();
    const count = reads.length;
    expect(count).toBeGreaterThan(0);

    await page.keyboard.press("ControlOrMeta+k");
    const palette = page.getByRole("dialog", { name: "Search workspace" });
    await palette.getByRole("combobox").fill(runId);
    await palette.getByRole("option", { name: lookup }).click();
    await expect(detail).toBeVisible();
    expect(reads.length).toBeGreaterThan(count);
    expect(writes).toEqual([]);
});
