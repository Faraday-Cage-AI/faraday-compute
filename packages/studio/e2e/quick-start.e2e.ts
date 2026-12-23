import { connect, token, url } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("threshold examples enter the real review without saving or starting compute", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await expect(
        page.getByRole("button", { name: "Examples", exact: true }),
    ).toHaveAttribute("aria-expanded", "false");
    await expect(page.getByText(/stock decisions/i)).toHaveCount(0);
    await page
        .getByRole("button", { name: "Classify by score · 60 examples" })
        .click();
    const flow = page.getByRole("region", { name: "Upload and train" });
    await expect(
        flow.getByRole("heading", { name: "Check your examples" }),
    ).toBeVisible();
    await expect(flow.getByText("60 ready")).toBeVisible();
    await expect(flow.getByText("60 groups")).toBeVisible();
    await expect(flow.getByRole("table").first()).toContainText("Score");
    await expect(flow.getByRole("table").first()).toContainText("Minimum");
    await expect(flow.getByRole("checkbox").first()).not.toBeChecked();
    await expect(flow.getByRole("button", { name: /^Save/ })).toBeDisabled();
    await flow.getByRole("button", { name: "Next", exact: true }).click();
    await expect(flow.getByText(/5–8 of 60/)).toBeVisible();
    await flow.getByRole("button", { name: "Close", exact: true }).click();
    await expect(flow).toBeHidden();
    await expect(
        page.getByRole("button", { name: "Classify by score · 60 examples" }),
    ).toBeFocused();
    expect(writes).toEqual(["/v1/data/synthetic-examples"]);
});

test("MCP handoff follows the page and contains no credential", async ({
    page,
    context,
}) => {
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.goto(url("/"));
    await connect(page);
    await page.getByRole("button", { name: "Use MCP" }).click();
    const dialog = page.getByRole("dialog", { name: "Faraday MCP" });
    await dialog.getByRole("combobox").selectOption("train");
    await dialog.getByRole("button", { name: "Copy prompt" }).click();
    await expect(dialog.getByRole("status")).toContainText("Copied");
    const prompt = await page.evaluate(() => navigator.clipboard.readText());
    expect(prompt).toContain('"goal":"train"');
    expect(prompt).toContain('"expected_workspace":"home"');
    expect(prompt.includes(token)).toBe(false);
    await dialog.getByRole("tab", { name: "Connect a client" }).click();
    const block = dialog.locator("pre");
    const json = JSON.parse(await block.innerText());
    expect(json.mcpServers["faraday-compute"].env.FARADAY_URL).toEqual(
        new URL(page.url()).origin,
    );
    expect(JSON.stringify(json).includes(token)).toBe(false);
    await dialog.getByRole("combobox").selectOption("toml");
    await expect(block).toContainText("[mcp_servers.faraday-compute.env]");
    await page.keyboard.press("Escape");
    await page.getByRole("button", { name: "Inference benchmarks" }).click();
    await expect(page.getByRole("tab", { name: "Benchmarks" })).toHaveAttribute(
        "aria-selected",
        "true",
    );
    await page.getByRole("button", { name: "Use MCP" }).click();
    await expect(dialog.getByRole("combobox")).toHaveValue("performance");
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
    ).toBe(true);
});

test("choosing a file on Overview previews it locally and restores focus", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const writes: string[] = [];
    page.on("request", (request) => {
        if (request.method() === "POST")
            writes.push(new URL(request.url()).pathname);
    });
    const input = page.getByLabel("Choose a training file");
    await expect(input).toBeVisible();
    await input.setInputFiles({
        name: "orders.csv",
        mimeType: "text/csv",
        buffer: Buffer.from("ID,Question,Answer\n1,Where?,Here\n2,Who?,Me"),
    });
    const flow = page.getByRole("region", { name: "Upload and train" });
    await expect(
        flow.getByRole("heading", { name: "Check your examples" }),
    ).toBeVisible();
    await expect(flow.getByText("orders.csv")).toBeVisible();
    await flow.getByRole("button", { name: "Close", exact: true }).click();
    await expect(input).toBeFocused();
    expect(writes).toEqual([]);
});

test("dropping a file on Overview enters local review without saving anything", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    const surface = page.getByRole("region", { name: "Next step" });
    const dataTransfer = await page.evaluateHandle(() => {
        const data = new DataTransfer();
        data.items.add(
            new File(
                ["ID,Question,Answer\n1,Where?,Here\n2,Who?,Me"],
                "review.csv",
                { type: "text/csv" },
            ),
        );
        return data;
    });
    await surface.dispatchEvent("dragover", { dataTransfer });
    await expect(page.getByText("Drop a file to review")).toBeVisible();
    await surface.dispatchEvent("drop", { dataTransfer });
    const flow = page.getByRole("region", { name: "Upload and train" });
    await expect(
        flow.getByRole("heading", { name: "Check your examples" }),
    ).toBeVisible();
    await expect(flow.getByText("review.csv")).toBeVisible();
    await flow.getByRole("button", { name: "Close", exact: true }).click();
    await expect(surface).toBeVisible();
    expect(writes).toEqual([]);
});

test("open a scoped MCP task directly from keyboard search", async ({
    page,
}) => {
    await page.goto(url("/models"));
    await connect(page);
    await page.keyboard.press("Control+k");
    const palette = page.getByRole("dialog", { name: "Search workspace" });
    await palette.getByRole("combobox").fill("mcp train");
    await expect(
        palette.getByRole("option", { name: /Preview training/ }),
    ).toBeVisible();
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog", { name: "Faraday MCP" });
    await expect(dialog.getByRole("combobox")).toHaveValue("train");
    await expect(dialog.getByText("faraday-train")).toBeVisible();
    await dialog.getByText("Full prompt").click();
    await expect(dialog.getByText(/"expected_workspace":"home"/)).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(page).toHaveURL(url("/models"));
});

test("workspace layout survives navigation and sample previews stay local", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const button = (name: string) => page.getByRole("button", { name });
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await button("List view").click();
    await expect(button("List view")).toHaveAttribute("aria-pressed", "true");
    const summary = page.getByRole("region", { name: "Workspace summary" });
    await expect(summary.getByText("Saved comparison reports")).toBeVisible();
    await summary.getByRole("link", { name: /^Evaluation reports/ }).click();
    await expect(
        page.getByRole("tablist", { name: "Evaluation views" }),
    ).toBeVisible();
    await expect
        .poll(() =>
            page.evaluate(
                () => document.documentElement.scrollWidth <= window.innerWidth,
            ),
        )
        .toBe(true);
    if ((page.viewportSize()?.width ?? 0) >= 768)
        await page.getByRole("link", { name: "Back to overview" }).click();
    else await page.goBack();
    await expect(button("List view")).toHaveAttribute("aria-pressed", "true");
    await button("Grid view").click();
    await expect(button("Grid view")).toHaveAttribute("aria-pressed", "true");
    const review = page.getByRole("region", { name: "Upload and train" });
    await button("Clean a CSV").click();
    await expect(review.getByText("60 ready")).toBeVisible();
    await expect(review.getByText("5 excluded")).toBeVisible();
    await expect(review.getByRole("checkbox").first()).not.toBeChecked();
    await review.getByRole("button", { name: "Close", exact: true }).click();
    await expect(button("Clean a CSV")).toBeFocused();
    await button("Generate synthetic data").click();
    await expect(
        review
            .getByRole("heading", {
                name: "Generate synthetic data",
                exact: true,
            })
            .first(),
    ).toBeVisible();
    await review.getByRole("button", { name: "Close", exact: true }).click();
    await expect(button("Generate synthetic data")).toBeFocused();
    expect(writes).toEqual([]);
});

test("inspect synthetic rows and open the same local review from Overview", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    const examples = page.getByRole("button", {
        name: "Examples",
        exact: true,
    });
    // Other tests can already have saved runs in the shared workspace.
    if ((await examples.getAttribute("aria-expanded")) === "false")
        await examples.click();
    const sheet = page.getByRole("table", { name: "Ready sample orders" });
    await expect(sheet.getByText(/Order 1 has/)).toBeVisible();
    await page.getByRole("button", { name: "Next sample rows" }).click();
    await expect(sheet.getByText(/Order 6 has/)).toBeVisible();
    await page.getByRole("button", { name: "Why 5 were excluded" }).click();
    const skipped = page.getByRole("table", { name: "Excluded sample orders" });
    await expect(skipped.getByRole("row")).toHaveCount(6);
    await expect(skipped.getByText("Duplicate question")).toBeVisible();
    await expect(skipped.getByText("Conflicting answer or group")).toHaveCount(
        2,
    );
    await expect(
        page.getByRole("button", { name: "Next sample rows" }),
    ).toBeDisabled();
    await page.getByRole("button", { name: /^Ready 60/ }).click();
    await expect(sheet.getByText(/Order 1 has/)).toBeVisible();
    await examples.click();
    await expect(sheet).toBeHidden();
    await examples.click();
    const review = page.getByRole("button", { name: /^Clean a CSV/ });
    await review.click();
    const editor = page.getByRole("region", { name: "Upload and train" });
    await expect(editor.getByText("60 ready", { exact: true })).toBeVisible();
    await expect(editor.getByText("5 excluded", { exact: true })).toBeVisible();
    await editor.getByRole("button", { name: "Close", exact: true }).click();
    await expect(review).toBeFocused();
    expect(writes).toEqual([]);
});

test("paste from Overview focuses an empty local editor and keeps approval explicit", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    const start = page.getByRole("button", { name: "Paste rows", exact: true });
    await start.click();
    const editor = page.getByRole("region", { name: "Upload and train" });
    const text = editor.getByLabel(/Paste rows with column names/);
    await expect(text).toBeFocused();
    await expect(text).toHaveValue("");
    await text.fill(
        "ID\tQuestion\tAnswer\n1\tOne?\tA\n2\tTwo?\tB\n3\tThree?\tC",
    );
    await text.press("Control+Enter");
    await expect(editor.getByText("pasted.tsv")).toBeVisible();
    await expect(editor.getByText("3 ready", { exact: true })).toBeVisible();
    await expect(editor.getByRole("checkbox").first()).not.toBeChecked();
    await editor.getByRole("button", { name: "Close", exact: true }).click();
    await expect(start).toBeFocused();
    await start.click();
    await expect(text).toHaveValue("");
    await expect(
        editor.getByRole("button", { name: "Review pasted rows" }),
    ).toBeDisabled();
    expect(writes).toEqual([]);
});

test("repair an excluded sample in place without sending anything", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    const examples = button("Examples");
    if ((await examples.getAttribute("aria-expanded")) === "false")
        await examples.click();
    await button("Why 5 were excluded").click();
    const fix = button("Fix row 63");
    await fix.click();
    const dialog = page.getByRole("region", { name: "Edit row" });
    await expect(
        dialog.getByRole("heading", { name: "Edit row 63" }),
    ).toBeVisible();
    const answer = dialog.getByLabel("Approved Answer");
    await expect(answer).toBeFocused();
    await answer.fill("hold");
    await button("Apply and recheck").click();
    const review = page.getByRole("region", { name: "Upload and train" });
    await expect(review.getByText("61 ready", { exact: true })).toBeVisible();
    await expect(review.getByText("4 excluded", { exact: true })).toBeVisible();
    await expect(review.getByRole("checkbox").first()).not.toBeChecked();
    await button("Undo edit to row 63").click();
    await expect(review.getByText("60 ready", { exact: true })).toBeVisible();
    await review.getByRole("button", { name: "Close", exact: true }).click();
    await expect(fix).toBeFocused();
    expect(writes).toEqual([]);
});
