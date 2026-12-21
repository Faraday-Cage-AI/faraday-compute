import type { APIRequestContext, Page } from "@playwright/test";
import { expect } from "./fixtures.ts";
import { callApi, openConnected } from "./helpers.ts";

// Use the workspace the operator just populated. Desktop and mobile
// projects share a server with the same workspace limit as production.
export async function verifyStorageReserve(
    page: Page,
    request: APIRequestContext,
    name: string,
    suitePath: string,
    body: unknown,
) {
    const budget = suitePath.replace(
        /\/data\/eval-suites$/,
        "/workspace-budget",
    );
    const storage = budget + "/storage";
    const first = await callApi<{ bytes: number }>(request, storage);
    expect(first.bytes).toBeGreaterThan(0);
    // Resubmitting the same content must not count the same physical files twice.
    await callApi(request, suitePath, body);
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    const writes: string[] = [];
    const reads: string[] = [];
    page.on("request", (r) => {
        const path = new URL(r.url()).pathname;
        if (r.method() === "POST") writes.push(path);
        if (path.endsWith("/workspace-budget/storage")) reads.push(path);
    });
    const open = async () => {
        await openConnected(page, "/budgets");
        await button("Workspaces · studio-e2e").click();
        await button("Open " + name).click();
        await expect(button("Workspaces · " + name)).toBeVisible();
    };
    await open();
    await button("Set monthly budget").click();
    const dialog = page.getByRole("dialog");
    await dialog.getByLabel("Monthly limit (USD)").fill("10");
    expect(reads).toEqual([]);
    const measurement = page.waitForResponse((r) => r.url().endsWith(storage));
    await button("Measure storage").click();
    const usage = await (await measurement).json();
    expect(usage.bytes).toBe(first.bytes);
    for (const kind of ["snapshots", "datasets", "environments"])
        expect(usage[kind].bytes).toBeGreaterThan(0);
    await dialog.getByLabel("Volume rate (USD per GiB-month)").fill("1");
    await button("Use estimate").click();
    const expected = Math.ceil((first.bytes * 1e6) / 2 ** 30);
    const reserve = dialog.getByLabel("Monthly storage reserve (USD)");
    expect(Number(await reserve.inputValue())).toBe(expected / 1e6);
    expect(writes).toEqual([]);
    expect(reads).toEqual([storage]);
    await button("Save budget").click();
    await expect(button("Edit budget")).toBeVisible();
    expect(writes).toEqual([budget]);
    const saved = await callApi<{
        storage_reserve_usd: string;
        available_usd: string;
    }>(request, budget);
    expect(saved.storage_reserve_usd).toBe((expected / 1e6).toFixed(6));
    expect(saved.available_usd).toBe(((10e6 - expected) / 1e6).toFixed(6));
    await open();
    await button("Edit budget").click();
    await expect(reserve).toHaveValue(String(expected / 1e6));
    expect(reads).toEqual([storage]);
    await button("Cancel").click();
    expect(writes).toEqual([budget]);
}
