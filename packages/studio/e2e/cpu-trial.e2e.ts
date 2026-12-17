import { expect, test } from "./fixtures.ts";
import { openConnected, uniqueName } from "./helpers.ts";

test("a new workspace can train, inspect errors, and try either side of the stock boundary without a GPU", async ({
    page,
}) => {
    await openConnected(page, "/");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    const name = uniqueName("cpu");
    await button("Workspaces · studio-e2e").click();
    await button("New workspace").click();
    await page.getByLabel("Workspace name").fill(name);
    await button("Create and open").click();
    await expect(button("Workspaces · " + name)).toBeVisible({
        timeout: 15000,
    });
    const calls: string[] = [];
    page.on("request", (request) => {
        if (request.method() === "POST")
            calls.push(new URL(request.url()).pathname);
    });
    await page.getByRole("button", { name: /^Try 60 examples/ }).click();
    const flow = page.getByRole("region", { name: "Upload and train" });
    await flow.getByRole("checkbox", { name: /I reviewed/ }).check();
    await button("Save and build evals").click();
    const panel = flow.getByRole("region", { name: "CPU trial" });
    await expect(panel).toBeVisible({ timeout: 15000 });
    expect(calls.some((url) => url.endsWith("/cpu-trial"))).toBe(false);
    const request = page.waitForResponse((r) => r.url().endsWith("/cpu-trial"));
    await button("Train and compare").click();
    const response = await request;
    expect(response.url()).toMatch(
        /\/w\/ws-[a-f\d]{16}\/v1\/data\/datasets\/[a-f\d]{64}\/cpu-trial$/,
    );
    const report = await response.json();
    expect(report).toMatchObject({
        mode: "labels",
        split: "dev",
        provider_requests: 0,
        retained: false,
        method: "numeric_comparison",
    });
    expect(report.train + report.dev + report.test_reserved).toBe(60);
    expect(report.candidate.correct).toBe(report.dev);
    expect(report.fixed).toBeGreaterThan(0);
    expect(report.regressed).toBe(0);
    await expect(panel).toContainText("Available ≥ Requested");
    await button("Review cases").click();
    await expect(
        panel.getByRole("region", { name: "Development cases" }),
    ).toBeVisible();
    await button("Edit and try this input").click();
    await expect(panel.getByLabel("New input")).not.toHaveValue("");
    await button("Enter quantities").click();
    const output = panel.getByRole("status");
    await panel.getByLabel("Requested").fill("25");
    await expect(button("Run prediction")).toBeDisabled();
    for (const [available, decision] of [
        ["24", "hold"],
        ["25", "ship"],
    ]) {
        await panel.getByLabel("Available").fill(available);
        await expect(output).toHaveCount(0);
        await button("Run prediction").click();
        await expect(output.locator("code").last()).toHaveText(decision);
    }
    expect(
        calls.every((path) =>
            /\/(cpu-trial|eval-suites|synthetic-examples)$/.test(path),
        ),
    ).toBe(true);
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth + 1,
        ),
    ).toBe(true);
});

test("the messy sample keeps the cleaned rows and asks again before saving for training", async ({
    page,
}) => {
    await openConnected(page, "/evals");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Upload and train").click();
    await button("Try a messy sample").click();
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await expect(page.getByText("60 ready")).toBeVisible();
    await expect(page.getByText("5 excluded")).toBeVisible();
    await page.getByRole("checkbox", { name: /I approve sending/ }).check();
    const practice = page.waitForRequest((r) =>
        r.url().endsWith("/reviewed-uploads/practice"),
    );
    await button("Check sample evals").click();
    const preview = (await practice).postDataJSON();
    await button("Review for training").click();
    const approval = page.getByRole("checkbox", {
        name: /I reviewed these examples/,
    });
    await expect(approval).not.toBeChecked();
    await expect(button("Save and build evals")).toBeDisabled();
    expect(writes).toHaveLength(1);
    await approval.check();
    const save = page.waitForRequest((r) => r.url().endsWith("/eval-suites"));
    await button("Save and build evals").click();
    const saved = (await save).postDataJSON();
    expect(saved).toMatchObject({
        evidence_kind: "synthetic",
        project: "workspace",
        approve_retained_copy: true,
        approved_for_training_and_evaluation: true,
    });
    expect(saved.rows).toHaveLength(60);
    expect(saved.rows).toEqual(preview.rows);
    expect(JSON.stringify(saved.rows)).not.toMatch(
        /buyer@|Customer email|omit/,
    );
    const panel = page.getByRole("region", { name: "CPU trial" });
    await expect(panel).toBeVisible({ timeout: 15000 });
    expect(writes).toHaveLength(2);
    const comparison = page.waitForResponse((r) =>
        r.url().endsWith("/cpu-trial"),
    );
    await button("Train and compare").click();
    expect(await (await comparison).json()).toMatchObject({
        method: "word_classifier",
        split: "dev",
        provider_requests: 0,
        retained: false,
    });
    await expect(panel.getByRole("table")).toContainText("Word classifier");
    await expect(panel).toContainText("No new wording.");
    expect(writes).toHaveLength(3);
});
