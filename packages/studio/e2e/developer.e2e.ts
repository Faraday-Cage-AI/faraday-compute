import { notice, openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("the developer page shows host commands and prepares API requests without sending them", async ({
    page,
    baseURL,
}) => {
    await openConnected(page, "/developer");
    await expect(
        page.getByRole("heading", { level: 1, name: "Developer tools" }),
    ).toBeVisible();
    await expect(
        page
            .getByRole("group", { name: "Developer tools actions" })
            .getByRole("link", { name: "API reference" }),
    ).toHaveAttribute("href", "/docs");
    await expect(page.locator("main pre:visible")).toHaveCount(0);
    await page.getByText("View request JSON", { exact: true }).click();
    await expect(page.locator("main pre:visible")).toHaveCount(1);
    await page.getByText("View request JSON", { exact: true }).click();
    await page.getByText("CLI commands", { exact: true }).click();
    await expect(
        page.getByRole("heading", { level: 3, name: "Start Studio" }),
    ).toBeVisible();
    await expect(
        page.getByText(`${new URL(baseURL ?? "").origin}/v1/plans`),
    ).toBeVisible();

    await expect(
        page
            .getByRole("group", { name: "API task" })
            .getByRole("radio", { name: "Capture a trace" }),
    ).toHaveAttribute("aria-checked", "true");
    const sent: string[] = [];
    page.on("request", (request) => {
        if (request.method() === "POST") sent.push(request.url());
    });
    const download = page.waitForEvent("download");
    await page.getByRole("button", { name: "Download JSON" }).click();
    expect((await download).suggestedFilename()).toBe("trace-request.json");
    await expect(
        notice(page, "Request JSON downloaded. Nothing submitted."),
    ).toBeVisible();
    expect(sent).toEqual([]);

    await page.getByRole("button", { name: "Use OpenTelemetry" }).click();
    const guide = page.getByRole("dialog", {
        name: "Use the traces you already collect",
    });
    await expect(guide).toBeVisible();
    await guide
        .getByRole("group", { name: "Application language" })
        .getByRole("radio", { name: "Node.js" })
        .click();
    await expect(guide.getByText("OpenTelemetry · Node.js")).toBeVisible();
    await guide.getByRole("button", { name: "Close" }).click();
    await expect(guide).toBeHidden();

    await page.getByRole("button", { name: "Connect services" }).click();
    await expect(
        page.getByRole("dialog", { name: "Follow a request across services" }),
    ).toBeVisible();
});

test("connecting an application shows its secret once, then lists and revokes it", async ({
    page,
}) => {
    const name = uniqueName("orders");
    await openConnected(page, "/developer");

    await page
        .getByRole("button", { name: "Connect an application" })
        .first()
        .click();
    const form = page.getByRole("dialog", { name: "Connect an application" });
    await form.getByLabel("Application name").fill(name);
    await form.getByLabel("Project").fill("synthetic");
    await form.getByLabel("Workflow").fill("shipment-review");
    await form.getByLabel("Service reference").fill("order-service");
    await form.getByLabel("Data origin").selectOption("synthetic");
    await form.getByRole("button", { name: "Create credential" }).click();

    const issued = page.getByRole("dialog", {
        name: "Save your application credential",
    });
    await expect(issued).toBeVisible();
    const secret = issued.getByLabel("Application credential", {
        exact: true,
    });
    await expect(secret).toHaveAttribute("type", "password");
    const value = await secret.inputValue();
    expect(value.length).toBeGreaterThan(20);
    expect(page.url()).not.toContain(value);
    expect(
        await page.evaluate(() =>
            JSON.stringify({ ...localStorage, ...sessionStorage }),
        ),
    ).not.toContain(value);
    await issued.getByRole("button", { name: "Close" }).click();
    await expect(issued).toBeHidden();

    await page.getByRole("button", { name: `Manage ${name}` }).click();
    const detail = page.getByRole("dialog", { name });
    await expect(detail).toBeVisible();
    await expect(detail.getByText("synthetic / shipment-review")).toBeVisible();
    await expect(detail.getByText(value)).toHaveCount(0);

    await detail.getByRole("button", { name: "Revoke credential" }).click();
    const confirm = page.getByRole("alertdialog", {
        name: "Revoke application credential",
    });
    await confirm.getByRole("button", { name: "Revoke credential" }).click();
    await expect(notice(page, "Credential revoked.")).toBeVisible();
    await expect(detail.getByText("revoked", { exact: true })).toBeVisible();
});

test("model provider setup validates the comparison and downloads targets.json", async ({
    page,
}) => {
    await openConnected(page, "/developer");

    await page.getByRole("button", { name: "Set up model providers" }).click();
    const form = page.getByRole("dialog", { name: "Set up model providers" });
    const reference = form.getByRole("group", { name: "Reference model" });
    const candidate = form.getByRole("group", { name: "Candidate 1" });
    await reference.getByLabel("Model ID").fill("llama-70b");
    await reference.getByLabel("Model revision").fill("2026-01");
    await candidate.getByLabel("Model ID").fill("private");
    await candidate.getByLabel("Model revision").fill("r7");
    await candidate.getByLabel("Base URL").fill("https://model.example.com/v1");
    await form.getByRole("button", { name: "Review configuration" }).click();

    const detail = page.getByRole("dialog", {
        name: "Your comparison configuration",
    });
    await expect(detail).toBeVisible();
    await expect(detail.getByText("Ready to download")).toBeVisible();
    const download = page.waitForEvent("download");
    await detail.getByRole("button", { name: "Download targets.json" }).click();
    expect((await download).suggestedFilename()).toBe("targets.json");

    await detail.getByRole("button", { name: "Edit choices" }).click();
    await expect(reference.getByLabel("Model ID")).toHaveValue("llama-70b");
});
