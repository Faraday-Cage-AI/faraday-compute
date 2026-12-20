import { readFile } from "node:fs/promises";
import { callApi, openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("review a messy order export, reopen it and withdraw the upload", async ({
    page,
    request,
}) => {
    const name = uniqueName("orders");
    const lines = [
        "Order ID,Question,Approved answer,Ordered on,Customer email,Notes",
        ...Array.from({ length: 60 }, (_, i) =>
            [
                "ref-" + Math.floor(i / 2),
                " Check step " + i + " ",
                "answer-" + i,
                i % 2 ? "2026-10-31" : "10/31/2026",
                "private@example.invalid",
                "unused-note",
            ].join(","),
        ),
        "ref-0,Check step 0,answer-0,,,",
        "ref-50,Ambiguous order,hold,,,",
        "ref-50,Ambiguous order,release,,,",
        "ref-51,Missing answer,,,,",
        "ref-52,,Missing question,,,",
        "ref-53,Truncated",
    ];
    const button = (label: string) =>
        page.getByRole("button", { name: label, exact: true });
    await openConnected(page, "/data");
    const writes: string[] = [];
    page.on("request", (req) => {
        if (req.method() === "POST") writes.push(new URL(req.url()).pathname);
    });
    await button("Upload and train").click();
    await page.locator("#training-export").setInputFiles({
        name: "orders.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(lines.join("\r\n")),
    });
    const flow = page.getByRole("region", { name: "Upload and train" });
    await flow.getByText("Why rows were excluded").click();
    for (const text of [
        "66 rows",
        "60 ready",
        "6 excluded",
        "30 groups",
        "3 unused columns stay local",
        "Row 62 · Duplicate question",
        "Row 63 · Conflicting answer or group",
        "Row 64 · Conflicting answer or group",
        "Row 65 · Missing value",
        "Row 66 · Missing value",
        "Row 67 · Malformed record",
        "answer-0",
    ])
        await expect(flow).toContainText(text);
    await page.getByLabel("Dataset name").fill(name);
    await page.getByLabel("Reviewer").fill("reviewer");
    await page.getByLabel("Approval reference").fill("Synthetic test");
    await expect(button("Save and build evals")).toBeDisabled();
    expect(writes).toEqual([]);
    await page
        .getByRole("checkbox", { name: /I reviewed these examples/ })
        .check();
    const saving = page.waitForResponse((r) =>
        r.url().endsWith("/v1/data/eval-suites"),
    );
    await button("Save and build evals").click();
    const response = await saving;
    expect(response.status()).toBe(201);
    const payload = response.request().postDataJSON();
    expect(payload.rows).toHaveLength(60);
    expect(JSON.stringify(payload)).not.toMatch(
        /ref-|private@|unused-note|2026|Ambiguous|Missing|Truncated/,
    );
    const saved = (await response.json()).dataset;
    expect(saved.counts.train + saved.counts.dev + saved.counts.test).toBe(60);
    await openConnected(page, "/data");
    await page.getByRole("tab", { name: /^Datasets/ }).click();
    await button("Open " + name).click();
    await button("Data permissions & sources").click();
    await button("Review source use").click();
    const report = page.getByRole("region", { name: "Source use" });
    await expect(report).toContainText("No active managed runs found.");
    const ready = page.waitForEvent("download");
    await button("Download report").click();
    const file = await ready;
    expect(file.suggestedFilename()).toBe(
        "source-use-" + saved.id.slice(0, 12) + ".json",
    );
    const receipt = JSON.parse(await readFile(await file.path(), "utf8"));
    expect(receipt.dataset_id).toBe(saved.id);
    expect(receipt.withdrawal).toBeNull();
    expect(JSON.stringify(receipt)).not.toMatch(
        /private@|unused-note|Check step|answer-/,
    );
    await button("Withdraw upload approval").click();
    await expect(report).toContainText("1 dataset");
    expect(writes).toEqual(["/v1/data/eval-suites"]);
    await button("Confirm withdrawal").click();
    await expect(report).toContainText("Approval withdrawn by");
    await expect(button("Train with these examples")).toBeDisabled();
    await expect(button("Evaluate this dataset")).toBeDisabled();
    const reopened = await callApi<{ source_eligibility: { usable: boolean } }>(
        request,
        "/v1/data/artifacts/datasets/" + saved.id,
    );
    expect(reopened.source_eligibility.usable).toBe(false);
    expect(writes).toEqual([
        "/v1/data/eval-suites",
        "/v1/data/datasets/" + saved.id + "/withdraw",
    ]);
});
