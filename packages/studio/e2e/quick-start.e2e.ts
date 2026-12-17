import { connect, token, url } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("stock examples enter the real review without saving or starting compute", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await page.getByRole("button", { name: "Try 60 examples" }).click();
    const flow = page.getByRole("region", { name: "Upload and train" });
    await expect(
        flow.getByRole("heading", { name: "Check your examples" }),
    ).toBeVisible();
    await expect(flow.getByText("60 ready")).toBeVisible();
    await expect(flow.getByText("60 groups")).toBeVisible();
    await expect(flow.getByRole("checkbox").first()).not.toBeChecked();
    await expect(flow.getByRole("button", { name: /^Save/ })).toBeDisabled();
    await flow.getByRole("button", { name: "Next", exact: true }).click();
    await expect(flow.getByText(/5–8 of 60/)).toBeVisible();
    await flow.getByRole("button", { name: "Close", exact: true }).click();
    await expect(flow).toBeHidden();
    await expect(
        page.getByRole("button", { name: "Try 60 examples" }),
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
