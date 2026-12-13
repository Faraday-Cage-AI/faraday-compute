import type { Page } from "@playwright/test";
import { connect, notice, openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

async function openDrafts(page: Page) {
    await page.getByRole("tab", { name: /^Drafts/ }).click();
    await expect(page.getByRole("tab", { name: /^Drafts/ })).toHaveAttribute(
        "aria-selected",
        "true",
    );
}

test("saves a learning draft and resumes it after reconnecting", async ({
    page,
}) => {
    const name = uniqueName("draft");
    await openConnected(page, "/training");
    await openDrafts(page);

    await page.getByRole("button", { name: "New draft" }).click();
    const form = page.getByRole("dialog", { name: "New learning draft" });
    await form.getByRole("textbox", { name: "Draft name" }).fill(name);
    await form
        .getByRole("combobox", { name: "How the model learns" })
        .selectOption("dpo");
    await expect(
        form.getByRole("combobox", { name: "Base model" }),
    ).toBeVisible();
    await form.getByRole("button", { name: "Save learning draft" }).click();
    await expect(form).toBeHidden();
    await expect(notice(page, "Learning draft saved.")).toBeVisible();

    let detail = page.getByRole("dialog", { name });
    await expect(detail.getByText("Saved draft")).toBeVisible();
    await expect(detail.getByText("Revision 1")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(detail).toBeHidden();

    // The token lives in memory only, so a reload needs a new connection.
    await page.reload();
    await connect(page);
    await openDrafts(page);
    const drafts = page.getByRole("tabpanel");
    await expect(
        drafts.getByRole("button", { name, exact: true }),
    ).toBeVisible();
    await expect(
        drafts
            .getByRole("row")
            .filter({ hasText: name })
            .getByText("Preferences"),
    ).toBeVisible();
    await drafts.getByRole("button", { name: `Resume ${name}` }).click();
    detail = page.getByRole("dialog", { name });
    await expect(detail.getByText("Revision 1")).toBeVisible();
    await expect(detail.getByText("Preferences")).toBeVisible();
    await expect(
        detail.getByRole("button", { name: "Edit choices" }),
    ).toBeVisible();
});
