import type { Page } from "@playwright/test";
import { isPhone, openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

for (const [label, viewport] of [
    ["desktop", { width: 1280, height: 800 }],
    ["phone", { width: 390, height: 844 }],
] as const) {
    test.describe(`on ${label}`, () => {
        test.use({ viewport });

        test("Manage opens the model names, which explain an empty list", async ({
            page,
        }) => {
            await openConnected(page, "/inference");
            await openManageItem(page, "Model names");

            const names = page.getByRole("dialog", { name: "Model names" });
            await expect(names).toBeVisible();
            await expect(
                names.getByText(
                    "Keep one name in your application. Switch its target when a new version is ready.",
                ),
            ).toBeVisible();
            await expect(
                names.getByRole("heading", { name: "No model names yet" }),
            ).toBeVisible();
            await expect(
                names.getByText("Start with a registered endpoint."),
            ).toBeVisible();

            await names.getByRole("button", { name: "Find by name" }).click();
            const find = page.getByRole("dialog", { name: "Find model name" });
            await find
                .getByRole("textbox", { name: "Model name" })
                .fill("no-such-name");
            await find.getByRole("button", { name: "Open" }).click();
            await expect(find.getByRole("alert")).toBeVisible();
            await find.getByRole("button", { name: "Cancel" }).click();
            await expect(find).toBeHidden();
            await expectNoOverflow(page);
        });

        test("Manage opens application access, which explains no grants and asks for a model first", async ({
            page,
        }) => {
            await openConnected(page, "/inference");
            await openManageItem(page, "Application access");

            const access = page.getByRole("dialog", { name: "Model access" });
            await expect(access).toBeVisible();
            await expect(
                access.getByRole("heading", { name: "No access granted" }),
            ).toBeVisible();
            await expect(
                access.getByText("Choose who can use a model and set a limit."),
            ).toBeVisible();
            // An operator token is not a company session, so teammates cannot be added.
            await expect(
                access.getByRole("button", { name: "Add teammate" }),
            ).toHaveCount(0);

            await access
                .getByRole("button", { name: "Connect an application" })
                .click();
            const prepare = page.getByRole("dialog", {
                name: "Prepare a model first",
            });
            await expect(prepare).toBeVisible();
            await expect(
                prepare.getByRole("button", { name: "Add endpoint" }),
            ).toBeVisible();
            await expect(
                prepare.getByRole("button", { name: "Manage budgets" }),
            ).toBeVisible();
            await expectNoOverflow(page);
        });
    });
}

async function openManageItem(page: Page, name: string) {
    await page.getByRole("button", { name: "Manage" }).click();
    await page.getByRole("menuitem", { name }).click();
}

async function expectNoOverflow(page: Page) {
    const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow, isPhone(page) ? "phone" : "desktop").toBeLessThanOrEqual(
        0,
    );
}
