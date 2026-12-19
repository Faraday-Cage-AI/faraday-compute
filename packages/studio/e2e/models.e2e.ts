import { openConnected, uniqueName, callApi } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("the models page explains an empty inventory and offers search", async ({
    page,
}) => {
    await openConnected(page, "/models");

    await expect(
        page.getByRole("heading", { name: "Trained models", exact: true }),
    ).toBeVisible();
    await expect(
        page.getByRole("heading", { name: "No trained models yet" }),
    ).toBeVisible();
    await expect(
        page.getByText(
            "Your weights and evaluation results will appear here after training.",
        ),
    ).toBeVisible();
    await expect(page.getByText(/^0 models shown · Checked /)).toBeVisible();
    await expect(
        page
            .getByRole("group", { name: "Models actions" })
            .getByRole("link", { name: "Inference" }),
    ).toHaveAttribute("href", "/studio/inference");

    const search = page.getByRole("searchbox", { name: "Find a model" });
    await expect(search).toBeVisible();
    await search.fill("no-such-model");
    await expect(
        page.getByRole("heading", { name: "No matching models" }),
    ).toBeVisible();
    await expect(
        page.getByText("Try a different name, dataset, run ID or weight hash."),
    ).toBeVisible();
});

test("advanced serving plans list saved serving plans and open the plan form", async ({
    page,
    request,
}) => {
    const name = uniqueName("serve");
    await callApi(request, "/v1/plans", {
        kind: "model",
        tenant: "studio-e2e",
        name,
        image: `registry.example/serve@sha256:${"a".repeat(64)}`,
        model_path: "/models/m",
        model_pvc: "model",
        api_key_secret: "inference-key",
        served_model_name: "chat",
    });

    await openConnected(page, "/models");
    await page.getByRole("button", { name: "Advanced serving plans" }).click();
    await expect(
        page.getByRole("button", { name: `Open ${name}` }),
    ).toBeVisible();

    await page.getByRole("button", { name: "New serving plan" }).click();
    const form = page.getByRole("dialog", { name: "New serving plan" });
    await expect(form).toBeVisible();
    await expect(
        form.getByText(/This does not submit a workload\./),
    ).toBeVisible();
    await form.getByRole("button", { name: "Cancel" }).click();
    await expect(form).toBeHidden();
});

test("checkpoint filters reach the operator and clear on mobile and desktop", async ({
    page,
}) => {
    await openConnected(page, "/models");
    const filters = page.getByRole("button", { name: "Filters", exact: true });
    await filters.focus();
    await filters.press("Enter");
    await page.getByRole("combobox", { name: "Base model" }).fill("tiny");
    await page
        .getByRole("combobox", { name: "Model type" })
        .selectOption("causal-lm");
    await page
        .getByRole("combobox", { name: "Training method" })
        .selectOption("sft");
    const response = page.waitForResponse(
        (r) =>
            r.url().includes("/v1/trained-models?") &&
            r.url().includes("evaluation=passed"),
    );
    await page
        .getByRole("combobox", { name: "Evaluation result" })
        .selectOption("passed");
    const result = await response;
    expect(result.ok()).toBe(true);
    expect((await result.json()).filters).toEqual({
        base_model: "tiny",
        kind: "causal-lm",
        method: "sft",
        evaluation: "passed",
    });
    await expect(
        page.getByRole("heading", { name: "No matching models" }),
    ).toBeVisible();
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth - window.innerWidth,
        ),
    ).toBeLessThanOrEqual(1);
    await page
        .getByRole("button", { name: "Clear search and filters" })
        .click();
    await expect(
        page.getByRole("combobox", { name: "Base model" }),
    ).toHaveValue("");
    await expect(
        page.getByRole("heading", { name: "No trained models yet" }),
    ).toBeVisible();
});
