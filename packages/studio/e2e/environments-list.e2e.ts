import { callApi, openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

interface SavedEnvironment {
    id: string;
    name?: string;
    spec?: { name?: string };
}

test("the environments list shows a saved environment and filters it", async ({
    page,
    request,
}) => {
    const saved = await callApi<SavedEnvironment>(
        request,
        "/v1/environments/example",
        {},
    );
    const name = saved.spec?.name ?? saved.name ?? "";

    await openConnected(page, "/environments");
    await expect(
        page.getByRole("heading", { level: 1, name: "Environments" }),
    ).toBeVisible();
    await expect(
        page.getByRole("button", { name, exact: true }).first(),
    ).toBeVisible();

    await page.getByRole("searchbox").fill("no-such-environment");
    await expect(
        page.getByRole("heading", { name: "No matching environments" }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Clear filters" }).click();
    await expect(
        page.getByRole("button", { name, exact: true }).first(),
    ).toBeVisible();

    const actions = page.getByRole("group", { name: "Environments actions" });
    await page.getByRole("tab", { name: /Comparisons/ }).click();
    await expect(
        actions.getByRole("button", { name: "New comparison" }),
    ).toBeVisible();
    await page.getByRole("tab", { name: /Environments/ }).click();
    await expect(
        actions.getByRole("button", { name: "Import", exact: true }),
    ).toBeVisible();
});

test("the environments import help shows CLI commands and runner status", async ({
    page,
}) => {
    await openConnected(page, "/environments");

    await page
        .getByRole("group", { name: "Environments actions" })
        .getByRole("button", { name: "Import", exact: true })
        .click();
    await page.getByRole("menuitem", { name: "Import JSONL" }).click();
    const form = page.getByRole("dialog", {
        name: "Import reviewed workflow traces",
    });
    await expect(form.getByLabel("JSONL records")).toBeVisible();
    await form.getByRole("button", { name: "Cancel" }).click();
    await expect(form).toBeHidden();

    await page
        .getByRole("button", { name: "Import help and runner status" })
        .click();
    await expect(
        page.getByText(
            "Tools use recorded results. Unrecorded actions are coverage gaps; live systems are not called.",
        ),
    ).toBeVisible();
    await expect(
        page.getByRole("region", { name: "Comparison availability" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "CLI commands" }).click();
    const cli = page.getByRole("dialog", { name: "Workflow environments" });
    await expect(cli.getByText(/faraday env example/)).toBeVisible();
});
