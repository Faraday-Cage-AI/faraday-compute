import { expect, test } from "./fixtures.ts";
import { openConnected, uniqueName } from "./helpers.ts";

test("a new workspace can train, inspect errors, and try either side of the score threshold without a GPU", async ({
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
    await button("Classify by score · 60 examples").click();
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
    await expect(panel).toContainText(
        "review when Minimum > Score, otherwise pass",
    );
    await button("Review cases").click();
    await expect(
        panel.getByRole("region", { name: "Development cases" }),
    ).toBeVisible();
    await button("Edit and try this input").click();
    await expect(panel.getByLabel("New input")).not.toHaveValue("");
    await button("Enter quantities").click();
    const output = panel.getByRole("status");
    await panel
        .getByRole("textbox", { name: "Minimum", exact: true })
        .fill("25");
    await expect(button("Run prediction")).toBeDisabled();
    for (const [score, decision] of [
        ["24", "review"],
        ["25", "pass"],
    ]) {
        await panel
            .getByRole("textbox", { name: "Score", exact: true })
            .fill(score);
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
    const prior = await (await comparison).json();
    expect(prior).toMatchObject({
        method: "word_classifier",
        split: "dev",
        provider_requests: 0,
        retained: false,
    });
    await expect(panel.getByRole("table")).toContainText("Word classifier");
    await expect(panel).toContainText("No new wording.");
    expect(writes).toHaveLength(3);
    await button("Try an input").click();
    const input = panel.getByLabel("New input");
    const example = "Order 803 was cleared to ship. Reply hold or release.";
    const response = panel
        .getByRole("region", { name: "Try an input" })
        .getByRole("status");
    const teach = async (prompt: string, answer: string) => {
        await input.fill(prompt);
        await button("Run prediction").click();
        await button("Teach this example").click();
        await expect(button("Add for review")).toBeDisabled();
        await panel.getByLabel("Correct answer").selectOption(answer);
        await button("Add for review").click();
        await expect(input).toHaveValue("");
    };
    await teach(example, "release");
    const review = panel.getByRole("region", { name: "Training review" });
    const approve = review.getByRole("checkbox");
    await expect(button("Preview retraining")).toBeDisabled();
    await approve.check();
    await teach(
        "Order 805 is blocked pending review. Reply hold or release.",
        "hold",
    );
    await expect(approve).not.toBeChecked();
    await review.getByRole("button", { name: "Remove" }).last().click();
    await expect(review).toContainText("Review 1 new example");
    expect(writes).toHaveLength(5);
    await approve.check();
    const fresh = review.getByLabel("Fresh cases file");
    const file = (text: string) => ({
        name: "followup.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(text),
    });
    await fresh.setInputFiles(file("input,answer\nOrder 902,\n"));
    await expect(review.getByRole("alert")).toContainText("No rows were sent");
    await expect(button("Preview retraining")).toBeDisabled();
    await fresh.setInputFiles(
        file(
            "input,answer,notes\nOrder 903 was cleared to ship. Reply hold or release.,release,omit\nOrder 904 has an active hold. Reply hold or release.,hold,unused",
        ),
    );
    await expect(review).toContainText("Review 2 cases");
    await expect(approve).not.toBeChecked();
    await approve.check();
    expect(writes).toHaveLength(5);
    const retrain = page.waitForResponse((r) =>
        r.url().endsWith("/cpu-revisions/preview"),
    );
    await button("Preview retraining").click();
    const retrained = await retrain;
    const revision = await retrained.json();
    expect(retrained.request().postData()).not.toMatch(/omit|unused/);
    expect(revision).toMatchObject({
        saved: false,
        practice_before: 0,
        practice_after: 1,
        validation: { count: 2, before: 1, after: 2, fixed: 1, regressed: 0 },
        source_dataset: prior.dataset_id,
        comparison: {
            provider_requests: 0,
            dev_sha256: prior.dev_sha256,
            train: prior.train + 1,
            dev: prior.dev,
            test_reserved: prior.test_reserved,
            baseline: { correct: prior.candidate.correct },
        },
    });
    await expect(review).toContainText("Practice only");
    const validation = review.getByRole("region", {
        name: "Fresh case results",
    });
    await expect(validation).toContainText("1/2 → 2/2");
    await validation.locator("summary").click();
    await expect(validation).toContainText("Order 903");
    const errors = validation.getByRole("button", { name: "hold 1 → 0" });
    await errors.click();
    await expect(validation.locator("li")).toHaveCount(1);
    await expect(validation.locator("li")).toContainText("Order 903");
    await errors.click();
    await expect(validation.locator("li")).toHaveCount(2);
    await validation.locator("summary").click();
    await expect(button("Teach this example")).toHaveCount(0);
    expect(writes).toHaveLength(6);
    const persist = page.waitForResponse((r) =>
        r.url().endsWith("/cpu-revisions"),
    );
    await button("Save new version").click();
    const stored = await persist;
    expect(stored.status()).toBe(201);
    expect(stored.request().postData()).not.toMatch(
        /Order 903|Order 904|checks/,
    );
    expect(stored.request().postDataJSON()).toMatchObject({
        preview_id: revision.preview_id,
        approve_storage: true,
        rows: [{ prompt: example, answer: "release" }],
    });
    await expect(review).toContainText(revision.name + " saved");
    await button("Open new version").click();
    await expect(panel).toContainText("previous one", { timeout: 15000 });
    await button("Train and compare").click();
    await expect(panel.getByRole("table")).toContainText("Previous version");
    await button("Try an input").click();
    await input.fill(example);
    await button("Run prediction").click();
    await expect(response.locator("code")).toHaveText(["hold", "release"]);

    const count = writes.length;
    const training = panel.getByLabel("Training corrections file");
    await expect(button("Upload corrections")).toBeVisible();
    await training.setInputFiles(file("input,answer\nOrder 821,unknown\n"));
    await expect(panel.getByRole("alert")).toContainText("unknown label");
    await expect(review).toHaveCount(0);
    await training.setInputFiles(
        file(
            "input,answer,group id,memo\nOrder 822 was cleared.,release,new-a,unused\nOrder 823 was blocked.,hold,new-b,unused",
        ),
    );
    await expect(review).toContainText("Review 2 new examples");
    await expect(panel.getByRole("alert")).toHaveCount(0);
    await expect(input).toHaveValue(example);
    await expect(approve).not.toBeChecked();
    await approve.check();
    await training.setInputFiles(
        file("input,answer\nOrder 822 was cleared.,release\n"),
    );
    await expect(panel.getByRole("alert")).toContainText("already in review");
    await expect(review).toContainText("Review 2 new examples");
    await expect(approve).not.toBeChecked();
    await approve.check();
    await training.setInputFiles(
        file("input,answer\nOrder 824 cannot ship.,hold\n"),
    );
    await expect(review).toContainText("Review 3 new examples");
    await expect(approve).not.toBeChecked();
    await expect(button("Preview retraining")).toBeDisabled();
    expect(writes).toHaveLength(count);
    await approve.check();
    const pending = page.waitForResponse((r) =>
        r.url().endsWith("/cpu-revisions/preview"),
    );
    await button("Preview retraining").click();
    const second = await pending;
    expect(second.request().postData()).not.toMatch(/new-a|new-b|unused/);
    expect(second.request().postDataJSON().rows[0].group).toMatch(
        /^[a-f0-9]{64}$/,
    );
    expect(await second.json()).toMatchObject({
        source_dataset: revision.preview_id,
        version: 3,
        added: 3,
        saved: false,
        comparison: { train: prior.train + 4, dev_sha256: prior.dev_sha256 },
    });
    await expect(review).toContainText("Version 3 preview");
    await button("Edit examples").click();
    await button("Discard all").click();
    await expect(review).toHaveCount(0);
    expect(writes).toHaveLength(count + 1);
    expect(
        writes.every((path) =>
            /\/(practice|eval-suites|cpu-trial|cpu-revisions|preview|eval-check)$/.test(
                path,
            ),
        ),
    ).toBe(true);
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth + 1,
        ),
    ).toBe(true);
});
