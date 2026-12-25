import { notice, openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

/** Keep requests unique, but replay the 40 group IDs that left the default test split empty. */
function records(tag: string): string {
    return Array.from({ length: 40 }, (_, index) =>
        JSON.stringify({
            id: `${tag}-${index}`,
            input: `Where is order ${tag}-${index}?`,
            expected: `Order ${tag}-${index} has shipped.`,
            entity: `orders-705952a1-customer-${index}`,
        }),
    ).join("\n");
}

test("import, build and download data", async ({ page }) => {
    const source = uniqueName("orders");
    const project = uniqueName("ops");
    const name = uniqueName("order-evals");
    await openConnected(page, "/data");
    const actions = page.getByRole("group", { name: "Data actions" });

    // Empty lists put the sample next to Import source. A populated list uses the toolbar.
    const sample = page.getByRole("button", { name: "Load sample" });
    await expect(sample).toHaveCount(1);
    await sample.click();
    await expect(
        notice(
            page,
            "Sample source and dataset created. Both are labeled synthetic.",
        ),
    ).toBeVisible();
    await expect(page.getByRole("tab", { name: /^Datasets/ })).toHaveAttribute(
        "aria-selected",
        "true",
    );
    await expect(
        page.getByRole("tabpanel").getByText("synthetic").first(),
    ).toBeVisible();

    const checkTable = async () => {
        const panel = page.getByRole("tabpanel");
        await expect(
            panel.getByRole("button", { name: /^Open / }).first(),
        ).toBeVisible();
        // Playwright clicks auto-scroll. Check the actual available width first.
        const table = panel.locator('[data-slot="table-container"]');
        await expect
            .poll(() => table.evaluate((el) => el.scrollWidth - el.clientWidth))
            .toBe(0);
    };
    await checkTable();
    await page.getByRole("tab", { name: /^Sources/ }).click();
    await checkTable();
    await actions.getByRole("button", { name: "Import source" }).click();
    const importForm = page.getByRole("dialog", { name: "Import source" });
    await importForm.getByLabel("Source file").setInputFiles({
        name: "orders.jsonl",
        mimeType: "application/jsonl",
        buffer: Buffer.from(records(source)),
    });
    await expect(importForm.getByText("orders.jsonl")).toBeVisible();
    const fill = (name: string, value: string) =>
        importForm.getByRole("textbox", { name, exact: true }).fill(value);
    await fill("Source name", source);
    await fill("Project", project);
    await fill("Included columns", "id, input, expected, entity");
    await fill("Approved by", "Ada");
    await fill("Permission reference", "synthetic-test-records");
    await fill("Permitted users or groups", "ops-reviewers");
    await importForm.getByRole("checkbox", { name: /I have approval/ }).click();
    await importForm.getByRole("button", { name: "Import source" }).click();
    await expect(importForm).toBeHidden();
    await expect(notice(page, "Source imported.")).toBeVisible();

    const snapshot = page.getByRole("dialog", { name: source });
    await expect(snapshot.getByText("40", { exact: true })).toBeVisible();
    await expect(
        snapshot.getByRole("cell", { name: `Where is order ${source}-0?` }),
    ).toBeVisible();
    await snapshot
        .getByRole("button", { name: "Prepare these examples" })
        .click();

    const build = page.getByRole("dialog", { name: "Build dataset" });
    await expect(build).toBeVisible();
    await expect(snapshot).toBeHidden();
    await expect(page.locator('[role="dialog"]:visible')).toHaveCount(1);
    await expect(
        build.getByRole("checkbox", { name: new RegExp(`^${source} · `) }),
    ).toBeChecked();
    await expect(
        build.getByText(/^Suggested from up to 50 records per source/),
    ).toBeVisible();
    await expect(
        build.getByRole("textbox", { name: "Expected answer field" }),
    ).toHaveValue("expected");
    await build.getByRole("textbox", { name: "Dataset name" }).fill(name);
    await build.getByRole("button", { name: "Build dataset" }).click();
    await expect(build).toBeHidden();
    await expect(notice(page, "Dataset built and validated.")).toBeVisible();

    const detail = page.getByRole("dialog", { name });
    await expect(detail.getByText("28 / 4 / 8", { exact: true })).toBeVisible();
    await detail.getByRole("button", { name: "Check evals" }).click();
    await expect(detail.getByText("Grader checked")).toBeVisible({
        timeout: 15000,
    });
    await expect(
        detail.getByRole("button", { name: source, exact: true }),
    ).toBeVisible();
    const [download] = await Promise.all([
        page.waitForEvent("download"),
        detail
            .getByRole("button", { name: "Download test.eval.jsonl" })
            .click(),
    ]);
    expect(download.suggestedFilename()).toBe("test.eval.jsonl");
    await expect(
        notice(page, "Export prepared: test.eval.jsonl"),
    ).toBeVisible();

    await detail
        .getByRole("switch", {
            name: "Build a reusable evaluation environment",
        })
        .click();
    const [saved] = await Promise.all([
        page.waitForResponse((response) =>
            response.url().endsWith("/benchmark-plan"),
        ),
        detail.getByRole("button", { name: "Save tasks only" }).click(),
    ]);
    expect(saved.ok()).toBe(true);
    const request = saved.request().postDataJSON();
    expect(request.approve_retained_copy).toBe(true);
    expect(request).not.toHaveProperty("benchmark");
    const result = await saved.json();
    expect(result.model_requests).toBe(0);
    expect(result).not.toHaveProperty("plan");
    await expect(
        detail.getByRole("button", { name: "Open environment" }),
    ).toBeVisible({ timeout: 20000 });

    await page.keyboard.press("Escape");
    await expect(detail).toBeHidden();
    await expect(page.getByRole("tab", { name: /^Datasets/ })).toHaveAttribute(
        "aria-selected",
        "true",
    );
    await page
        .getByRole("combobox", { name: "Filter by project" })
        .selectOption(project);
    await expect(
        page
            .getByRole("tabpanel")
            .getByRole("button", { name: `Open ${name}` }),
    ).toBeVisible();
});

test("multi-field preview keeps one set of headers and the complete model input", async ({
    page,
}, info) => {
    await openConnected(page, "/data");
    await page
        .getByRole("button", { name: "Upload and train", exact: true })
        .click();
    const flow = page.getByRole("region", { name: "Upload and train" });
    const button = (name: string) =>
        flow.getByRole("button", { name, exact: true });
    await button("Try multiple fields").click();
    const table = flow.getByRole("table");
    for (const name of ["Item", "Score", "Minimum"]) {
        await expect(
            table.getByRole("columnheader", { name, exact: true }),
        ).toHaveCount(1);
        if (info.project.name === "desktop") {
            await expect(
                table.locator("tbody").getByText(name, { exact: true }).first(),
            ).toBeHidden();
        } else {
            await expect(
                table.locator("tbody").getByText(name, { exact: true }).first(),
            ).toBeVisible();
        }
    }
    await expect(flow).not.toContainText("0 unused columns");
    await expect(table.getByText("Sample 1", { exact: true })).toBeVisible();
    await button("Show JSON").click();
    await expect(table).toContainText('"Item":"Sample 1"');
    await button("Show fields").click();
    await button("Next").click();
    await expect(table.getByText("Sample 5", { exact: true })).toBeVisible();
    await button("Edit row 6").click();
    await expect(
        flow.getByRole("textbox", { name: "Item", exact: true }),
    ).toHaveValue("Sample 5");
    await button("Cancel edit").click();
    await expect(button("Edit row 6")).toBeEnabled();
});

test("repair a private table locally before requesting a quote", async ({
    page,
}) => {
    await openConnected(page, "/data");
    const writes: string[] = [];
    page.on("request", (r) => {
        if (
            r.method() === "POST" &&
            /\/v1\/(data|managed-runs)\//.test(r.url())
        )
            writes.push(r.url());
    });
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Upload and train").click();
    await page.getByLabel(/CSV, TSV/).setInputFiles({
        name: "stock.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(
            [
                "ID,Question,Units,Decision,Unused",
                "1,Check,5,yes,private",
                "2,Check,7,no,private",
                "3,Ask buyer@example.invalid,2,yes,private",
                "4,Partial,3,,private",
            ].join("\n"),
        ),
    });
    await page.getByText("Additional input fields").click();
    await button("+ Units").click();
    await button("Mask contact details").click();
    await page.getByText("Why rows were excluded").click();
    await button("Fix row 5").click();
    await page.getByRole("textbox", { name: "Decision" }).fill("check");
    await button("Apply and recheck").click();
    await expect(page.getByText("4 ready")).toBeVisible();
    await expect(
        page.getByRole("table").filter({ hasText: "[email]" }),
    ).toBeVisible();
    await expect(
        page.getByRole("region", { name: "Upload and train" }),
    ).not.toContainText("buyer@");
    expect(writes).toEqual([]);
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
    ).toBe(true);
});

test("a messy file goes from Evaluations to a temporary grader check without AWS", async ({
    page,
}) => {
    await openConnected(page, "/evals");
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Upload and train").click();
    await button("Try a messy sample").click();
    await expect(page.getByText("60 ready")).toBeVisible();
    await expect(page.getByText("5 excluded")).toBeVisible();
    await expect(button("Check sample evals")).toBeDisabled();
    await page.getByRole("checkbox", { name: /I approve sending/ }).check();
    const request = page.waitForRequest((r) =>
        r.url().endsWith("/reviewed-uploads/practice"),
    );
    await button("Check sample evals").click();
    const body = (await request).postDataJSON();
    expect(body.rows).toHaveLength(60);
    expect(JSON.stringify(body)).not.toMatch(/buyer@|Customer email|omit/);
    const check = page.getByRole("region", { name: "Evaluation checks" });
    await expect(check.getByText("Grader checked")).toBeVisible({
        timeout: 15000,
    });
    await check.getByText("How this was checked").click();
    await expect(check).toContainText("Final test answers were never scored");
    await expect(button("Start training on AWS")).toHaveCount(0);
    expect(writes).toEqual(["/v1/data/reviewed-uploads/practice"]);
    expect(
        await page.evaluate(
            () => document.documentElement.scrollWidth <= window.innerWidth,
        ),
    ).toBe(true);
    await button("Back to examples").click();
    await expect(button("Check sample evals")).toBeDisabled();
    await button("Close").click();
    await expect(
        page.getByRole("tab", { name: /Workflow runs/ }),
    ).toBeVisible();
});
