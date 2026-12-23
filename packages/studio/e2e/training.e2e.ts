import { openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("an empty training page opens an example and keeps drafts and job plans reachable", async ({
    page,
}) => {
    await openConnected(page, "/training");

    const runs = page.getByRole("tab", { name: /^Runs/ });
    await expect(runs).toHaveAttribute("aria-selected", "true");
    const panel = page.getByRole("tabpanel");
    await expect(
        panel.getByRole("button", { name: "Refresh training runs" }),
    ).toBeVisible();
    const search = panel.getByRole("searchbox", { name: "Search runs" });
    await expect(
        panel.getByRole("heading", { name: "No training runs yet" }),
    ).toBeVisible();
    await expect(search).toBeHidden();
    await expect(panel.getByRole("group", { name: "Run status" })).toBeHidden();
    const example = panel.getByRole("button", { name: "Try a sample CSV" });
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await example.click();
    const review = page.getByRole("region", { name: "Upload and train" });
    await expect(review.getByText("60 ready")).toBeVisible();
    await expect(review.getByText("5 excluded")).toBeVisible();
    await review.getByRole("button", { name: "Close", exact: true }).click();
    await expect(example).toBeFocused();
    expect(writes).toEqual([]);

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
