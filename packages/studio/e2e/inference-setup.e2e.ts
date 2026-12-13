import { openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("Add endpoint reviews and saves an AWS Bedrock setup for host approval", async ({
    page,
}) => {
    const name = uniqueName("bedrock");
    await openConnected(page, "/inference");

    await page.getByRole("button", { name: "Add endpoint" }).first().click();
    const form = page.getByRole("dialog", {
        name: "Add an inference endpoint",
    });
    await expect(form).toBeVisible();
    await expect(form.getByRole("combobox", { name: "Provider" })).toHaveValue(
        "bedrock",
    );
    await expect(form.getByText(/Uses the host's AWS identity/)).toBeVisible();
    await expect(form.getByRole("textbox", { name: "Base URL" })).toHaveCount(
        0,
    );

    await form.getByRole("textbox", { name: "Endpoint name" }).fill(name);
    await form
        .getByRole("textbox", { name: "AWS account ID" })
        .fill("123456789012");
    await form
        .getByRole("textbox", { name: "Model ID" })
        .fill("anthropic.claude-3-haiku-20240307-v1:0");
    await form.getByRole("textbox", { name: "Model revision" }).fill("2026-01");
    await form.getByRole("textbox", { name: "AWS region" }).fill("us-east-1");
    await form
        .getByRole("textbox", { name: "Data permission reference" })
        .fill("Synthetic test data only");
    await form.getByRole("button", { name: "Review endpoint" }).click();

    const review = page.getByRole("dialog", { name: "Review model setup" });
    await expect(review).toBeVisible();
    await expect(review.getByText("Not yet confirmed saved")).toBeVisible();
    await expect(
        review.getByText("AWS IAM · 123456789012 · us-east-1"),
    ).toBeVisible();
    await expect(
        review.getByText("https://bedrock-runtime.us-east-1.amazonaws.com", {
            exact: true,
        }),
    ).toBeVisible();
    await review.getByRole("button", { name: "Save setup" }).click();

    const saved = page.getByRole("dialog", { name });
    await expect(saved).toBeVisible();
    await expect(
        saved.getByText("Saved model setup · Version 1"),
    ).toBeVisible();
    await expect(saved.getByText("Awaiting host approval")).toBeVisible();
    await expect(
        saved.getByText(
            /^faraday inference setup apply [a-f0-9-]{36} --expected-digest [a-f0-9]{64} --approve$/,
        ),
    ).toBeVisible();

    await saved
        .getByRole("button", { name: "Configuration and manual setup" })
        .click();
    const download = page.waitForEvent("download");
    await saved.getByRole("button", { name: "Download endpoint.json" }).click();
    expect((await download).suggestedFilename()).toBe("endpoint.json");

    await saved.getByRole("button", { name: "Review AWS access plan" }).click();
    const plan = page.getByRole("dialog", { name: "Review AWS access" });
    await expect(plan.getByText("No resources changed")).toBeVisible();
    await expect(
        plan.getByRole("button", { name: "Download access plan" }),
    ).toBeVisible();
    await plan.getByRole("button", { name: "Back to setup" }).click();

    await page
        .getByRole("dialog", { name })
        .getByRole("button", { name: "Saved setups" })
        .click();
    const list = page.getByRole("dialog", { name: "Saved setups" });
    await expect(list.getByRole("button", { name })).toBeVisible();
    await expect(
        list.getByText("Awaiting host approval").first(),
    ).toBeVisible();
});
