import { openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("the training page lists runs with filters and keeps drafts and job plans reachable", async ({
    page,
}) => {
    await openConnected(page, "/training");

    const runs = page.getByRole("tab", { name: /^Runs/ });
    await expect(runs).toHaveAttribute("aria-selected", "true");
    const panel = page.getByRole("tabpanel");
    await expect(
        panel.getByRole("group", { name: "Run status" }),
    ).toBeVisible();
    await expect(
        panel.getByRole("button", { name: "All", exact: true }),
    ).toHaveAttribute("aria-pressed", "true");
    await expect(
        panel.getByRole("combobox", { name: "Filter by base model" }),
    ).toBeVisible();
    await expect(
        panel.getByRole("button", { name: "Refresh training runs" }),
    ).toBeVisible();

    const search = panel.getByRole("searchbox", { name: "Search runs" });
    await search.fill("no-such-run");
    await expect(
        panel.getByRole("heading", {
            name: /^(No matching runs|No training runs yet)$/,
        }),
    ).toBeVisible();

    await page.getByRole("tab", { name: /^Drafts/ }).click();
    await expect(search).toBeHidden();
    await expect(
        page.getByRole("tabpanel").getByRole("searchbox", {
            name: "Search drafts",
        }),
    ).toHaveValue("");
    await expect(
        page
            .getByRole("group", { name: "Training actions" })
            .getByRole("button", { name: "New draft" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Advanced job plans" }).click();
    await page.getByRole("button", { name: "New job plan" }).click();
    const form = page.getByRole("dialog", { name: "New training plan" });
    await expect(form).toBeVisible();
    await form.getByRole("button", { name: "Cancel" }).click();
    await expect(form).toBeHidden();

    await page.getByRole("button", { name: "Training methods" }).click();
    await expect(
        page.getByRole("list", { name: "Training methods" }),
    ).toBeVisible();
});
