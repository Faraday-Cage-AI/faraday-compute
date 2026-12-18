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

test("opens a draft for the exact uploaded data without submitting a run", async ({
    page,
}) => {
    await openConnected(page, "/");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    const name = uniqueName("upload");
    await button("Workspaces · studio-e2e").click();
    await button("New workspace").click();
    await page.getByLabel("Workspace name").fill(name);
    await button("Create and open").click();
    await expect(button("Workspaces · " + name)).toBeVisible({
        timeout: 15000,
    });
    await button("Stock decisions · 60 examples").click();
    await page.getByRole("checkbox", { name: /I reviewed/ }).check();
    const saved = page.waitForResponse((r) => r.url().endsWith("/eval-suites"));
    await button("Save and build evals").click();
    const { dataset } = await (await saved).json();
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await button("Create training draft").click({ timeout: 15000 });
    const form = page.getByRole("dialog", { name: "New learning draft" });
    await expect(
        form.getByRole("combobox", { name: "Reviewed data" }),
    ).toHaveValue("datasets:" + dataset.id);
    await form.getByRole("textbox", { name: "Draft name" }).fill(name);
    const savedDraft = page.waitForResponse(
        (r) =>
            r.url().endsWith("/training-drafts") &&
            r.request().method() === "POST",
    );
    await button("Save learning draft").click();
    expect((await (await savedDraft).json()).spec.source).toEqual({
        kind: "datasets",
        id: dataset.id,
    });
    await expect(
        page.getByRole("dialog", { name }).getByText("Saved draft"),
    ).toBeVisible();
    expect(writes).toHaveLength(1);
    expect(writes[0]).toMatch(/\/v1\/training-drafts$/);
});
