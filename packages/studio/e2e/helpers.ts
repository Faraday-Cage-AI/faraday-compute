import { randomBytes } from "node:crypto";
import { expect, type APIRequestContext, type Page } from "@playwright/test";

/** The operator token the test server accepts, from playwright.config.ts. */
export const token = process.env.FARADAY_E2E_TOKEN ?? "";

export const url = (path: string) => `/studio${path === "/" ? "/" : path}`;

/** Phones get the navigation as a sheet opened from the header. */
export function isPhone(page: Page): boolean {
    return (page.viewportSize()?.width ?? 0) < 768;
}

/** Where the sidebar's links and controls are: the page, or the opened sheet on phones. */
export async function navigation(page: Page) {
    if (!isPhone(page)) return page.locator("body");
    await page.getByRole("button", { name: "Toggle navigation" }).click();
    const sheet = page.getByRole("dialog", { name: "Navigation" });
    await expect(sheet).toBeVisible();
    return sheet;
}

export const notice = (page: Page, text: string) =>
    page.getByRole("status").filter({ hasText: text });

/** Connects with the operator token through the workspace gate's dialog. */
export async function connect(page: Page) {
    await page.getByRole("button", { name: "Connect to instance" }).click();
    const dialog = page.getByRole("dialog", {
        name: "Connect to this instance",
    });
    await dialog.getByLabel("Operator token").fill(token);
    await dialog.getByRole("button", { name: "Connect", exact: true }).click();
    await expect(notice(page, "Connected.")).toBeVisible();
    await expect(dialog).toBeHidden();
}

export async function expectSignedOutGate(page: Page) {
    await expect(
        page.getByRole("heading", { level: 2, name: "Open your workspace" }),
    ).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Connect to instance" }),
    ).toBeVisible();
}

/** Opens a Studio page and connects with the operator token. */
export async function openConnected(page: Page, path: string) {
    await page.goto(url(path));
    await connect(page);
}

/**
 * Calls the operator API with the test token, to create the records a test needs. Fails
 * the test unless the status is 2xx. Every test shares one server, so give seeded
 * records names from `uniqueName`.
 */
export async function callApi<T = unknown>(
    request: APIRequestContext,
    path: string,
    body?: unknown,
    method = body === undefined ? "GET" : "POST",
): Promise<T> {
    const response = await request.fetch(path, {
        method,
        headers: { Authorization: `Bearer ${token}` },
        data: body,
    });
    expect(
        response.ok(),
        `${method} ${path} returned ${response.status()}: ${await response.text()}`,
    ).toBe(true);
    return (await response.json()) as T;
}

/** A lowercase name no other test or project in this run uses, valid as a slug. */
export function uniqueName(prefix: string): string {
    return `${prefix}-${randomBytes(4).toString("hex")}`;
}
