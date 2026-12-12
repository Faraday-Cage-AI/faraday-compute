import { expect, type Page } from "@playwright/test";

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
