import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("extra comparison questions stay in the final test through review and save", async ({
    page,
}) => {
    await openConnected(page, "/evals");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    const field = (name: string) =>
        page.getByRole("spinbutton", { name, exact: true });
    await button("Generate data").click();
    await page.getByLabel("First field").fill("Stock");
    await page.getByLabel("Second field").fill("Demand");
    await page.getByLabel(/If Stock/).fill("yes");
    await page.getByLabel("Otherwise").fill("no");
    await field("Random seed").fill("2612197");
    await field("Edge cases (%)").fill("50");
    await page
        .getByLabel("Extra tests with new wording")
        .selectOption({ label: "120 questions" });
    await field("Examples").fill("881");
    await expect(button("Preview examples")).toBeDisabled();
    await field("Examples").fill("320");
    const request = page.waitForResponse((r) =>
        r.url().endsWith("/synthetic-examples"),
    );
    await button("Preview 440 examples").click();
    const response = await (await request).json();
    const counts = { train: 201, dev: 57, test: 182 };
    expect(response).toMatchObject({
        count: 440,
        model_requests: 0,
        recipe: { wording_test: { count: 120, style: "stock_request" } },
        wording_test: { counts },
    });
    await expect(
        page.getByText("201 train · 57 development · 182 test"),
    ).toBeVisible();
    await expect(button("Generate more")).toHaveCount(0);
    await button("Review all 440 examples").click();
    await expect(page.getByText(/last 120 questions/)).toBeVisible();
    await expect(field("Rows to add")).toHaveCount(0);
    await expect(button("Generate more")).toHaveCount(0);
    await expect(button("Edit row 1")).toBeDisabled();
    await expect(button("Exclude row 1")).toBeDisabled();
    await expect(button("Save and build evals")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /I reviewed these examples/ })
        .check();
    const saving = page.waitForResponse((r) =>
        r.url().endsWith("/eval-suites"),
    );
    await button("Save and build evals").click();
    const saved = await saving;
    expect(saved.request().postDataJSON().test_only_group).toBe(
        response.rows[439].group,
    );
    expect((await saved.json()).dataset.counts).toEqual(counts);
});
