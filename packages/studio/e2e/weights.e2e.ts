import {
    runId,
    sagemakerCatalog,
    servableRun,
} from "../src/lib/features/training/testing/fixtures.ts";
import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("large training files keep distinct commands and canceling the picker reads no weights", async ({
    page,
}) => {
    const run = servableRun();
    const root = "/v1/managed-runs";
    const names = [
        "model-00001-of-00002.safetensors",
        "model-00002-of-00002.safetensors",
    ];
    const reads: string[] = [];
    const files = Object.fromEntries(
        names.map((name, i) => [
            name,
            { bytes: 64 * 1024 ** 2, sha256: String(i + 1).repeat(64) },
        ]),
    );
    await page.route("**/v1/managed-runs**", (route) => {
        const path = new URL(route.request().url()).pathname;
        if (path === root) return route.fulfill({ json: { items: [run] } });
        if (path === root + "/catalog")
            return route.fulfill({ json: sagemakerCatalog() });
        if (path === root + "/" + runId) return route.fulfill({ json: run });
        if (path.endsWith("/artifact"))
            return route.fulfill({
                json: { model: { files }, adapter: { files: {} } },
            });
        if (path.includes("/files/")) {
            reads.push(path);
            return route.abort();
        }
        return route.continue();
    });
    await page.addInitScript(() => {
        Object.defineProperty(window, "showSaveFilePicker", {
            value: async () => {
                throw new DOMException("Dismissed", "AbortError");
            },
        });
    });
    await openConnected(page, "/training");
    await page.getByRole("button", { name: "first-run" }).click();
    const detail = page.getByRole("dialog", { name: "first-run" });
    await detail
        .getByRole("button", { name: "Model files", exact: true })
        .click();
    const save = detail.getByRole("button", {
        name: "Save to disk merged/" + names[0],
    });
    await save.click();
    await expect(save).toBeEnabled();
    const command = detail.getByRole("region", {
        name: "Verified download command",
    });
    for (const [index, name] of names.entries()) {
        await detail
            .getByRole("button", { name: "Download command merged/" + name })
            .click();
        await expect(command).toBeFocused();
        await expect(command).toBeInViewport();
        await expect(command).toContainText("out='./" + name + "'");
        await expect(command).toContainText(String(index + 1).repeat(64));
        await expect(command).not.toContainText(names[1 - index]);
        await expect(
            command.getByRole("button", { name: "Copy command" }),
        ).toBeEnabled();
    }
    await expect
        .poll(() => detail.evaluate((d) => d.scrollWidth - d.clientWidth))
        .toBeLessThanOrEqual(1);
    expect(reads).toEqual([]);
});
