import { expect, test } from "./fixtures.ts";
import { openConnected } from "./helpers.ts";

test("preview fresh order groups from Monitor without saving or including a trace", async ({
    page,
}) => {
    await openConnected(page, "/inference");
    await page.getByRole("tab", { name: "Monitor" }).click();
    await page
        .getByRole("combobox", { name: "Practice task" })
        .selectOption("order_release");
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
