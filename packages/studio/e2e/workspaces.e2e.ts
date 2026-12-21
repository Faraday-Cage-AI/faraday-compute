import { openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";
import { verifyStorageReserve } from "./retained-storage.ts";

test("create a workspace, generate reviewed examples and keep its evals separate", async ({
    page,
    request,
}) => {
    const name = uniqueName("lab");
    await openConnected(page, "/evals");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Workspaces · studio-e2e").click();
    await button("New workspace").click();
    await page.getByLabel("Workspace name").fill(name);
    await button("Create and open").click();
    await expect(button("Workspaces · " + name)).toBeVisible({
        timeout: 15000,
    });
    await button("Generate data").click();
    const field = (name: string) =>
        page.getByRole("spinbutton", { name, exact: true });
    await field("Examples").fill("1001");
    await expect(button("Preview examples")).toBeDisabled();
    await field("Examples").fill("40");
    await field("Edge cases (%)").fill("30");
    await field("Random seed").fill("13");
    const preview = page.waitForResponse((r) =>
        r.url().endsWith("/synthetic-examples"),
    );
    await button("Preview 40 examples").click();
    const res = await preview;
    expect(res.url()).toMatch(
        /\/w\/ws-[a-f\d]{16}\/v1\/data\/synthetic-examples$/,
    );
    expect(await res.json()).toMatchObject({
        count: 40,
        edge_cases: 12,
        model_requests: 0,
        recipe: { seed: 13 },
    });
    await expect(page.getByText(/40 examples · 12 edge cases/)).toBeVisible();
    await field("Random seed").fill("14");
    await expect(button("Review all 40 examples")).toHaveCount(0);
    const second = page.waitForResponse((r) =>
        r.url().endsWith("/synthetic-examples"),
    );
    await button("Preview 40 examples").click();
    const original = (await (await second).json()).rows;
    await field("Rows to add").fill("10");
    await button("Generate more").click();
    await expect(page.getByText(/50 examples · 15 edge cases/)).toBeVisible();
    await button("Review all 50 examples").click();
    await expect(page.getByText("50 ready")).toBeVisible();
    await button("Workspaces · " + name).click();
    await expect(button("Open studio-e2e")).toBeDisabled();
    await expect(button("New workspace")).toBeDisabled();
    await page.keyboard.press("Escape");
    await expect(page.getByText("50 ready")).toBeVisible();
    const approval = page.getByRole("checkbox", {
        name: /I reviewed these examples/,
    });
    await approval.check();
    await field("Rows to add").fill("1");
    await button("Generate more").click();
    await expect(page.getByText("51 ready")).toBeVisible();
    await expect(approval).not.toBeChecked();
    await expect(button("Save and build evals")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /I reviewed these examples/ })
        .check();
    const save = page.waitForResponse((r) => r.url().endsWith("/eval-suites"));
    await button("Save and build evals").click();
    const saved = await save;
    expect(saved.url()).toEqual(
        res.url().replace("synthetic-examples", "eval-suites"),
    );
    const posted = saved.request().postDataJSON();
    expect(posted.rows).toHaveLength(51);
    expect(posted.rows.slice(0, 40)).toEqual(original);
    expect(
        new Set(posted.rows.map((r: { group: string }) => r.group)).size,
    ).toBe(51);
    expect(await saved.json()).toMatchObject({
        dataset: { project: "workspace", evidence_kind: "synthetic" },
        evaluation: {
            model_requests: 0,
            environment_id: expect.stringMatching(/^[a-f0-9]{64}$/),
        },
    });
    await expect(page.getByText("Grader checked")).toBeVisible({
        timeout: 15000,
    });
    await field("Max new examples").fill("6");
    await button("Preview examples").click();
    await expect(page.getByText(/First line of each prompt/)).toHaveCount(1);
    await button("Show full inputs").click();
    await expect(page.getByText(/"request":/).first()).toBeVisible();
    await button("Show changes").click();
    await button("Select all 6").click();
    await button("Approve 6 for training").click();
    await expect(
        page.getByText(/6 synthetic training examples added/),
    ).toBeVisible({ timeout: 15000 });
    await button("Workspaces · " + name).click();
    await button("Open studio-e2e").click();
    await expect(button("Workspaces · studio-e2e")).toBeVisible();
    await expect(page.getByText("Grader checked")).toHaveCount(0);
    await test.step("Measure the saved files and confirm the reserve in the same workspace", async () => {
        await verifyStorageReserve(
            page,
            request,
            name,
            new URL(saved.url()).pathname,
            posted,
        );
    });
});

test("paste spreadsheet rows locally without a file or an API write", async ({
    page,
}) => {
    await openConnected(page, "/data");
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(r.url());
    });
    await page
        .getByRole("button", { name: "Upload and train", exact: true })
        .click();
    await page.getByText("Paste a table or JSON").click();
    await page
        .getByLabel(/Paste rows with column names/)
        .fill("ID\tQuestion\tAnswer\n1\tOne?\tA\n2\tTwo?\tB\n3\tThree?\tC");
    await page.getByRole("button", { name: "Review pasted rows" }).click();
    await expect(page.getByText("3 ready", { exact: true })).toBeVisible();
    await expect(page.getByText(/3 rows · Company data/)).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Save and build evals" }),
    ).toBeDisabled();
    expect(writes).toEqual([]);
});
test("generate stock and QA cases, extend the preview and build evals", async ({
    page,
}) => {
    await openConnected(page, "/evals");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Generate data").click();
    await page
        .getByRole("combobox", { name: "Task", exact: true })
        .selectOption("order_release");
    await expect(
        page.getByText("unreserved stock covers the order"),
    ).toBeVisible();
    await page
        .getByRole("spinbutton", { name: "Examples", exact: true })
        .fill("48");
    const preview = page.waitForResponse((r) =>
        r.url().endsWith("/synthetic-examples"),
    );
    await button("Preview 48 examples").click();
    const data = await (await preview).json();
    expect(data).toMatchObject({
        version: "order-release-v1",
        labels: { ship: 12, hold: 36 },
        model_requests: 0,
    });
    expect(
        new Set(
            data.rows.map(
                (row: { prompt: string }) =>
                    row.prompt.match(/QA ([A-Z])\b/)?.[1],
            ),
        ).size,
    ).toBe(26);
    await page.getByRole("spinbutton", { name: "Rows to add" }).fill("48");
    await button("Generate more").click();
    await button("Review all 96 examples").click();
    await expect(page.getByText("96 ready")).toBeVisible();
    await page
        .getByRole("checkbox", { name: /I reviewed these examples/ })
        .check();
    const save = page.waitForResponse((r) => r.url().endsWith("/eval-suites"));
    await button("Save and build evals").click();
    const saved = await save;
    expect(saved.request().postDataJSON().rows.slice(0, 48)).toEqual(data.rows);
    expect(await saved.json()).toMatchObject({
        dataset: { evidence_kind: "synthetic" },
        evaluation: { model_requests: 0, metric: "exact_match" },
    });
    await expect(page.getByText("Grader checked")).toBeVisible({
        timeout: 15000,
    });
});
