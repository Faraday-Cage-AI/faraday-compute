import { callApi, openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("opens the saved version from Evaluations and checks the grader without starting a model", async ({
    page,
    request,
}) => {
    const { dataset } = await callApi<{ dataset: { id: string } }>(
        request,
        "/v1/data/demo",
        undefined,
        "POST",
    );
    await openConnected(page, "/evals");
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await page.getByRole("tab", { name: /^Datasets/ }).click();
    await page
        .getByRole("searchbox", { name: "Search datasets" })
        .fill(dataset.id);
    const panel = page.getByRole("tabpanel");
    await panel.getByRole("button", { name: /View results/ }).click();
    await expect(panel.getByText(/No benchmark runs saved/)).toBeVisible();
    await panel.getByRole("button", { name: "Compare checkpoints" }).click();
    const dialog = page.getByRole("dialog", { name: "Compare checkpoints" });
    await expect(
        dialog.getByText(/No language model checkpoints are available/),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    expect(writes).toEqual([]);
    await panel.getByRole("button", { name: "Check evals" }).click();
    await expect(panel.getByText("Grader checked")).toBeVisible({
        timeout: 15000,
    });
    await expect(
        panel.getByRole("button", { name: "Compare models", exact: true }),
    ).toBeVisible();
    expect(writes).toEqual([`/v1/data/datasets/${dataset.id}/eval-check`]);
});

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
