import { callApi, notice, openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

interface SeededPlan {
    id: string;
    digest: string;
    namespace: string;
}

/** Saves a serving plan draft for the e2e tenant. Saving a plan starts no workload. */
function seedModelPlan(
    request: Parameters<typeof callApi>[0],
    name: string,
): Promise<SeededPlan> {
    return callApi<SeededPlan>(request, "/v1/plans", {
        kind: "model",
        tenant: "studio-e2e",
        name,
        image: `registry.example/serve@sha256:${"a".repeat(64)}`,
        model_path: "/models/m",
        model_pvc: "model",
        api_key_secret: "inference-key",
        served_model_name: "chat",
    });
}

test("the deployment page lists a saved plan and opens its review", async ({
    page,
    request,
}) => {
    const name = uniqueName("deploy");
    const seeded = await seedModelPlan(request, name);

    await openConnected(page, "/deployment");
    await expect(
        page.getByText(
            "Review cluster configuration, workload state and release gates.",
        ),
    ).toBeVisible();
    await expect(
        page.getByRole("heading", { name: "Compute setups" }),
    ).toBeVisible();
    await expect(
        page.getByRole("heading", { name: "Instance configuration" }),
    ).toBeVisible();
    await expect(
        page.getByRole("link", { name: "Setup commands" }),
    ).toHaveAttribute("href", "/studio/developer");

    await page.getByRole("button", { name: `Open ${name}` }).click();
    const detail = page.getByRole("dialog", { name });
    await expect(detail).toBeVisible();
    if (seeded.id.length > 24)
        await detail.getByRole("button", { name: "Show full plan ID" }).click();
    await expect(detail.getByText(seeded.id, { exact: true })).toBeVisible();
    await detail.getByRole("button", { name: "Show full digest" }).click();
    await expect(
        detail.getByText(seeded.digest, { exact: true }),
    ).toBeVisible();
    await expect(detail.getByText("draft", { exact: true })).toBeVisible();
    await expect(
        detail.getByRole("button", { name: "Review and approve" }),
    ).toBeEnabled();
    await expect(
        detail.getByRole("button", { name: "Delete namespace" }),
    ).toBeDisabled();
    await expect(
        detail.getByRole("button", { name: "Delete namespace" }),
    ).toHaveAccessibleDescription(
        "Cluster writes are disabled on this instance. Approval saves a decision; it does not start the workload.",
    );

    const download = page.waitForEvent("download");
    await detail.getByRole("button", { name: "Download YAML" }).click();
    expect((await download).suggestedFilename()).toBe(`${name}.yaml`);
    await expect(notice(page, `Export prepared: ${name}.yaml`)).toBeVisible();
});

test("adding a compute setup explains that it stores configuration only", async ({
    page,
}) => {
    await openConnected(page, "/deployment");

    await page.getByRole("button", { name: "Add compute setup" }).click();
    const form = page.getByRole("dialog", { name: "Add compute setup" });
    await expect(form).toBeVisible();
    await expect(
        form.getByText(
            /This stores configuration only\. It creates no cloud resources\./,
        ),
    ).toBeVisible();
    await expect(form.getByLabel("Setup name")).toBeVisible();
    await expect(form.getByLabel("Storage class")).toBeVisible();
    await expect(form.getByLabel("Model volume size (GiB)")).toBeHidden();
    await form.getByRole("button", { name: "Advanced settings" }).click();
    await expect(form.getByLabel("Model volume size (GiB)")).toHaveValue("100");
    await expect(form.getByLabel("Dataset volume size (GiB)")).toHaveValue(
        "10",
    );

    await form.getByRole("button", { name: "Cancel" }).click();
    await expect(form).toBeHidden();
});
