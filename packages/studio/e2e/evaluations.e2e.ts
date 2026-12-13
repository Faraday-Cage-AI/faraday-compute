import { openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("the evaluations page switches views and keeps each view's action", async ({
    page,
}) => {
    await openConnected(page, "/evals");

    await expect(
        page.getByRole("heading", { level: 1, name: "Evaluations" }),
    ).toBeVisible();
    const actions = page.getByRole("group", { name: "Evaluations actions" });
    await expect(
        actions.getByRole("button", { name: "New comparison" }),
    ).toBeVisible();

    await page.getByRole("tab", { name: /Model comparisons/ }).click();
    await expect(
        actions.getByRole("button", { name: "Compare models" }),
    ).toBeVisible();

    await page.getByRole("tab", { name: /Job plans/ }).click();
    await expect(
        actions.getByRole("button", { name: "New evaluation" }),
    ).toBeVisible();
    await expect(page.getByPlaceholder("Search plans")).toBeVisible();
});

test("quality, cost and load tests open assumptions, the load test command and the release check", async ({
    page,
}) => {
    await openConnected(page, "/evals");

    await page
        .getByRole("button", { name: "Quality, cost and load tests" })
        .click();
    await expect(
        page.getByRole("heading", { name: "Quality & cost" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Set cost assumptions" }).click();
    const form = page.getByRole("dialog", {
        name: "Set comparison assumptions",
    });
    await expect(form.getByLabel("Model 1 · target name")).toHaveValue(
        "frontier-api",
    );
    await form.getByRole("button", { name: "Cancel" }).click();
    await expect(form).toBeHidden();

    await page.getByRole("button", { name: "Load test command" }).click();
    const help = page.getByRole("dialog", { name: "Run a load test" });
    await expect(
        help.getByText(/uv run faraday learn benchmark CAPABILITY_ID/),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(help).toBeHidden();

    await page.getByRole("button", { name: "Release check" }).click();
    await expect(
        page
            .getByRole("status")
            .getByText(
                "Create a serving plan and its evaluation before checking release eligibility.",
            ),
    ).toBeVisible();
    await expect(
        page.getByRole("dialog", { name: "Check release eligibility" }),
    ).toHaveCount(0);
});
