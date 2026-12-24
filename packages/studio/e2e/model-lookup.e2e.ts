import { trainedModel } from "../src/lib/features/models/testing/fixtures.ts";
import {
    servableRun,
    sagemakerCatalog,
} from "../src/lib/features/training/testing/fixtures.ts";
import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("search opens the chosen checkpoint, its training run and its saved weights without compute", async ({
    page,
}) => {
    const models = ["a", "b", "c"].map((id, i) => ({
        ...trainedModel(id),
        name: "harbor-sft",
        base_model: "qwen3-06b-harbor",
        method: "sft_env",
        created_at: `2026-12-13T1${i}:14:00Z`,
        updated_at: `2026-12-13T1${i}:23:00Z`,
    }));
    const saved = servableRun();
    const runs = models.map((model) => ({
        ...saved,
        id: model.id,
        created_at: model.created_at,
        request: {
            ...saved.request,
            name: model.name,
            model: model.base_model,
            recipe: { method: model.method },
        },
    }));
    const writes: string[] = [];
    await page.route(/\/v1\/(?:managed-runs|trained-models)/, async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        if (request.method() !== "GET") {
            writes.push(url.pathname);
            return route.abort();
        }
        if (url.pathname === "/v1/managed-runs/catalog")
            return route.fulfill({ json: sagemakerCatalog() });
        if (url.pathname === "/v1/managed-runs")
            return route.fulfill({ json: { items: runs } });
        if (url.pathname === "/v1/trained-models")
            return route.fulfill({
                json: {
                    items: models,
                    query: "",
                    errors: [],
                    next_cursor: null,
                },
            });
        const model = models.find(
            (m) => url.pathname === "/v1/trained-models/" + m.id,
        );
        const run = runs.find(
            (r) => url.pathname === "/v1/managed-runs/" + r.id,
        );
        if (model || run) return route.fulfill({ json: model ?? run });
        return route.continue();
    });
    await openConnected(page, "/");
    await page.keyboard.press("ControlOrMeta+k");
    const palette = page.getByRole("dialog", { name: "Search workspace" });
    await palette.getByRole("combobox").fill("Harbor SFT");
    const rows = palette.getByRole("option", { name: /harbor-sft/ });
    await expect(rows).toHaveCount(3);
    expect(new Set(await rows.allTextContents()).size).toEqual(3);
    await expect(palette).not.toContainText(models[0].id);
    // Sample the exit animation too. Checking only the next dialog misses
    // the brief empty state that used to replace a successful match.
    const exit = await palette.evaluateHandle((panel) => {
        const state = { emptied: false };
        const observer = new MutationObserver(() => {
            if (
                panel.isConnected &&
                panel.textContent?.includes("No matching records.")
            )
                state.emptied = true;
        });
        observer.observe(panel, { subtree: true, childList: true });
        return { state, observer };
    });
    await rows.nth(1).click();
    await expect(palette).toBeHidden();
    const emptied = await exit.evaluate(({ state, observer }) => {
        observer.disconnect();
        return state.emptied;
    });
    await exit.dispose();
    expect(emptied).toBe(false);
    const dialog = page.getByRole("dialog", { name: "harbor-sft" });
    await expect(
        dialog.getByRole("button", { name: "View training run" }),
    ).toBeVisible();
    const selected = page.waitForRequest((request) => {
        const url = new URL(request.url());
        return (
            url.pathname === "/v1/managed-runs/" + models[1].id &&
            url.searchParams.get("include_cases") === "true"
        );
    });
    await dialog.getByRole("button", { name: "View training run" }).click();
    await selected;
    await dialog.getByRole("button", { name: "View saved model" }).click();
    await expect(
        dialog.getByRole("button", { name: "View training run" }),
    ).toBeVisible();
    expect(writes).toEqual([]);
});
