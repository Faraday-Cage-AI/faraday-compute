import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("review paired order decisions and keep all four variants together", async ({
    page,
}) => {
    await openConnected(page, "/evals");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Generate data").click();
    await page
        .getByRole("combobox", { name: "Task", exact: true })
        .selectOption("order_release");
    await page
        .getByRole("checkbox", { name: "Test four versions of each order" })
        .check();
    const preference = page.getByRole("checkbox", {
        name: /Include a rejected answer/,
    });
    await expect(preference).not.toBeChecked();
    await button("Preview 480 examples").click();
    await expect(button("Review all 480 examples")).toBeVisible();
    await preference.check();
    await expect(button("Review all 480 examples")).toHaveCount(0);
    const first = page.waitForResponse((r) =>
        r.url().endsWith("/record-practice"),
    );
    await button("Preview 480 examples").click();
    const preview = await first;
    expect(preview.request().postDataJSON()).toEqual({
        task: "order_release",
        seed: 42,
        count: 480,
        offset: 0,
        pairs: true,
    });
    const data = await preview.json();
    expect(data.model_requests).toBe(0);
    expect(data.rows).toHaveLength(480);
    await button("Review all 480 examples").click();
    await expect(page.getByText("120 groups", { exact: true })).toBeVisible();
    await expect(button("Save and build evals")).toBeDisabled();
    await page.getByRole("spinbutton", { name: "Rows to add" }).fill("20");
    const append = page.waitForResponse((r) =>
        r.url().endsWith("/record-practice"),
    );
    await button("Generate more").click();
    const more = await append;
    expect(more.request().postDataJSON()).toMatchObject({
        offset: 480,
        count: 20,
        pairs: true,
    });
    await expect(page.getByText("125 groups", { exact: true })).toBeVisible();
    await page
        .getByRole("checkbox", { name: /I reviewed these examples/ })
        .check();
    const saving = page.waitForResponse((r) =>
        r.url().endsWith("/eval-suites"),
    );
    await button("Save and build evals").click();
    const response = await saving;
    const rows = response.request().postDataJSON().rows;
    expect(rows).toEqual([...data.rows, ...(await more.json()).rows]);
    expect(
        rows.every(
            (r: { answer: string; rejected: string }) =>
                r.rejected === (r.answer === "ship" ? "hold" : "ship"),
        ),
    ).toBe(true);
    const { evaluation } = await response.json();
    for (const split of ["train", "dev", "test"]) {
        expect(evaluation.counts[split]).toBe(
            4 * evaluation.group_counts[split],
        );
    }
});

test("review order notes with separate wording and verify the saved development split", async ({
    page,
}) => {
    await openConnected(page, "/evals");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Generate data").click();
    await page
        .getByRole("combobox", { name: "Task", exact: true })
        .selectOption("order_release");
    const notes = page.getByRole("checkbox", {
        name: "Use different wording for evaluation",
    });
    await expect(notes).toHaveCount(0);
    await page
        .getByRole("checkbox", { name: "Test four versions of each order" })
        .check();
    await expect(notes).not.toBeChecked();
    await button("Preview 480 examples").click();
    await expect(button("Review all 480 examples")).toBeVisible();
    await notes.check();
    await expect(button("Review all 480 examples")).toHaveCount(0);
    const first = page.waitForResponse((r) =>
        r.url().endsWith("/record-practice"),
    );
    await button("Preview 480 examples").click();
    expect(await (await first).json()).toMatchObject({
        version: "order-notes-v1",
        recipe: { varied_wording: true, seed: 42, count: 480 },
        model_requests: 0,
    });
    await page.getByRole("spinbutton", { name: "Rows to add" }).fill("20");
    const extra = page.waitForRequest((r) =>
        r.url().endsWith("/record-practice"),
    );
    await button("Generate more").click();
    expect((await extra).postDataJSON()).toMatchObject({
        offset: 480,
        count: 20,
        varied_wording: true,
    });
    await button("Review all 500 examples").click();
    await expect(page.getByText("125 groups", { exact: true })).toBeVisible();
    await expect(button("Save and build evals")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /I reviewed these examples/ })
        .check();
    const saving = page.waitForResponse((r) =>
        r.url().endsWith("/eval-suites"),
    );
    await button("Save and build evals").click();
    const saved = await saving;
    expect(saved.request().postDataJSON()).toMatchObject({
        name: "order-notes",
        evidence_kind: "synthetic",
    });
    expect((await saved.json()).evaluation).toMatchObject({
        counts: { train: 300, dev: 100, test: 100 },
        controls: { checked: 100, new_wording: 100, constant_hits: 75 },
        model_requests: 0,
    });
    const checks = page.getByRole("region", { name: "Evaluation checks" });
    await expect(checks).toContainText("Development examples with new wording");
    await expect(checks).toContainText("100 of 100");
});

test("preview fresh order groups from Monitor without saving or including a trace", async ({
    page,
}) => {
    await openConnected(page, "/inference");
    await page.getByRole("tab", { name: "Monitor" }).click();
    const practice = page.getByRole("combobox", { name: "Practice task" });
    await expect(practice).toHaveValue("custom");
    await practice.selectOption({ label: "Order fulfillment" });
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    const preview = page.waitForRequest((r) =>
        r.url().endsWith("/record-practice"),
    );
    await page.getByRole("button", { name: "Preview 480 examples" }).click();
    expect((await preview).postDataJSON()).toEqual({
        task: "order_release",
        count: 480,
        seed: expect.any(Number),
        offset: 0,
    });
    await expect(page.getByText("480 ready")).toBeVisible();
    await expect(page.getByText("120 groups")).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Save and build evals" }),
    ).toBeDisabled();
    await page.getByRole("button", { name: "Back to monitor" }).click();
    await expect(
        page.getByRole("combobox", { name: "Practice task" }),
    ).toBeVisible();
    expect(writes).toEqual(["/v1/data/record-practice"]);
});

test("generate matched orders, keep the split intact and try a new decision", async ({
    page,
}) => {
    await openConnected(page, "/evals");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    const field = (name: string) =>
        page.getByRole("spinbutton", { name, exact: true });
    await button("Generate data").click();
    await page
        .getByRole("combobox", { name: "Task", exact: true })
        .selectOption("order_release");
    await page
        .getByRole("checkbox", { name: "Test four versions of each order" })
        .check();
    await field("Examples").fill("15");
    await expect(button("Preview examples")).toBeDisabled();
    await field("Examples").fill("432");
    const preview = page.waitForResponse((r) =>
        r.url().endsWith("/record-practice"),
    );
    await button("Preview 432 examples").click();
    const initial = await preview;
    expect(initial.request().postDataJSON()).toEqual({
        task: "order_release",
        count: 432,
        seed: 42,
        offset: 0,
    });
    await field("Rows to add").fill("3");
    await expect(button("Generate more")).toBeDisabled();
    await field("Rows to add").fill("48");
    await button("Generate more").click();
    await button("Review all 480 examples").click();
    await expect(page.getByText("480 ready")).toBeVisible();
    await expect(button("Save and build evals")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /I reviewed these examples/ })
        .check();
    const saving = page.waitForResponse((r) =>
        r.url().endsWith("/eval-suites"),
    );
    await button("Save and build evals").click();
    const saved = await saving;
    expect(saved.request().postDataJSON().rows.slice(0, 432)).toEqual(
        (await initial.json()).rows,
    );
    const { evaluation } = await saved.json();
    for (const split of ["train", "dev", "test"]) {
        expect(evaluation.counts[split]).toBe(
            4 * evaluation.group_counts[split],
        );
    }
    const trial = page.waitForResponse((r) => r.url().endsWith("/cpu-trial"));
    await button("Train and compare").click();
    const report = await (await trial).json();
    expect(report).toMatchObject({
        split: "dev",
        method: "order_tree",
        candidate: { correct: evaluation.counts.dev },
        test_reserved: evaluation.counts.test,
        provider_requests: 0,
        retained: false,
    });
    const panel = page.getByRole("region", { name: "CPU trial" });
    await expect(panel.getByRole("table")).toContainText(
        "Stock and QA classifier",
    );
    await button("Try an input").click();
    for (const [qa, stock, expected] of [
        ["B", 16, "ship"],
        ["B", 15, "hold"],
        ["F", 16, "hold"],
    ] as const) {
        await panel
            .getByLabel("New input")
            .fill(`Order 12 | Reserved 4 | QA ${qa} | Stock ${stock}`);
        const next = page.waitForResponse((r) =>
            r.url().endsWith("/cpu-trial"),
        );
        await button("Run prediction").click();
        expect((await (await next).json()).prediction.candidate).toBe(expected);
        await expect(
            panel
                .getByRole("region", { name: "Try an input" })
                .getByRole("status"),
        ).toContainText(expected);
    }
});
