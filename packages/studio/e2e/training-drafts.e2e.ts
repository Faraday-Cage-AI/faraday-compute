import type { Page } from "@playwright/test";
import {
    callApi,
    connect,
    notice,
    openConnected,
    uniqueName,
} from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

async function openDrafts(page: Page) {
    await page.getByRole("tab", { name: /^Drafts/ }).click();
    await expect(page.getByRole("tab", { name: /^Drafts/ })).toHaveAttribute(
        "aria-selected",
        "true",
    );
}

test("saves a learning draft and resumes it after reconnecting", async ({
    page,
}) => {
    const name = uniqueName("draft");
    await openConnected(page, "/training");
    await openDrafts(page);

    await page.getByRole("button", { name: "New draft" }).click();
    const form = page.getByRole("dialog", { name: "New learning draft" });
    await form.getByRole("textbox", { name: "Draft name" }).fill(name);
    await form
        .getByRole("combobox", { name: "How the model learns" })
        .selectOption("dpo");
    await expect(
        form.getByRole("combobox", { name: "Base model" }),
    ).toBeVisible();
    await form.getByRole("button", { name: "Save learning draft" }).click();
    await expect(form).toBeHidden();
    await expect(notice(page, "Learning draft saved.")).toBeVisible();

    let detail = page.getByRole("dialog", { name });
    await expect(detail.getByText("Saved draft")).toBeVisible();
    await expect(detail.getByText("Revision 1")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(detail).toBeHidden();

    // The token lives in memory only, so a reload needs a new connection.
    await page.reload();
    await connect(page);
    await openDrafts(page);
    const drafts = page.getByRole("tabpanel");
    await expect(
        drafts.getByRole("button", { name, exact: true }),
    ).toBeVisible();
    await expect(
        drafts
            .getByRole("row")
            .filter({ hasText: name })
            .getByText("Preferences"),
    ).toBeVisible();
    await drafts.getByRole("button", { name: `Resume ${name}` }).click();
    detail = page.getByRole("dialog", { name });
    await expect(detail.getByText("Revision 1")).toBeVisible();
    await expect(detail.getByText("Preferences")).toBeVisible();
    await expect(
        detail.getByRole("button", { name: "Edit choices" }),
    ).toBeVisible();
});

test("recovers lost draft replies without replaying a write or starting training", async ({
    page,
    request,
}) => {
    const name = uniqueName("recover");
    await openConnected(page, "/training");
    await openDrafts(page);
    const writes: string[] = [];
    let path = "";
    page.on("request", (r) => {
        if (!["GET", "HEAD", "OPTIONS"].includes(r.method())) {
            writes.push(r.method() + " " + new URL(r.url()).pathname);
        }
    });
    // Let the real API commit both revisions. Only the replies are lost.
    await page.route("**/v1/training-drafts**", async (route) => {
        const method = route.request().method();
        if (method !== "POST" && method !== "PATCH") return route.continue();
        const response = await route.fetch({ maxRetries: 0 });
        expect(response.ok()).toBe(true);
        const record = await response.json();
        if (method === "POST") {
            path = "/v1/training-drafts/" + record.id;
            return route.abort("failed");
        }
        return route.fulfill({ status: 502, body: "Bad Gateway" });
    });

    await page.getByRole("button", { name: "New draft" }).click();
    const form = page.getByRole("dialog", { name: "New learning draft" });
    await form.getByRole("textbox", { name: "Draft name" }).fill(name);
    await form.getByRole("button", { name: "Save learning draft" }).click();
    const detail = page.getByRole("dialog", { name });
    await expect(detail.getByText("Revision 1")).toBeVisible();
    await detail.getByRole("button", { name: "Edit choices" }).click();
    const edit = page.getByRole("dialog", { name: "Edit learning draft" });
    await edit
        .getByRole("combobox", { name: "How the model learns" })
        .selectOption("dpo");
    await edit.getByRole("button", { name: "Save learning draft" }).click();
    await expect(edit).toBeHidden();
    await expect(detail.getByText("Revision 2")).toBeVisible();
    await expect(detail.getByText("Preferences")).toBeVisible();
    expect(writes).toEqual(["POST /v1/training-drafts", "PATCH " + path]);
    expect(await callApi(request, path + "/events")).toHaveLength(2);

    await page.reload();
    await connect(page);
    await openDrafts(page);
    await page.getByRole("button", { name: "Resume " + name }).click();
    await expect(detail.getByText("Revision 2")).toBeVisible();
    await expect(detail.getByText("Preferences")).toBeVisible();
    await expect(
        detail.getByText("Saving the draft costs nothing."),
    ).toBeVisible();
});

test("opens a draft for the exact uploaded data without submitting a run", async ({
    page,
}) => {
    await openConnected(page, "/");
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    const name = uniqueName("upload");
    await button("Workspaces · studio-e2e").click();
    await button("New workspace").click();
    await page.getByLabel("Workspace name").fill(name);
    await button("Create and open").click();
    await expect(button("Workspaces · " + name)).toBeVisible({
        timeout: 15000,
    });
    await button("Classify by score · 60 examples").click();
    await page.getByRole("checkbox", { name: /I reviewed/ }).check();
    const saved = page.waitForResponse((r) => r.url().endsWith("/eval-suites"));
    await button("Save and build evals").click();
    const { dataset } = await (await saved).json();
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() === "POST") writes.push(new URL(r.url()).pathname);
    });
    await button("Create training draft").click({ timeout: 15000 });
    const form = page.getByRole("dialog", { name: "New learning draft" });
    await expect(
        form.getByRole("combobox", { name: "Reviewed data" }),
    ).toHaveValue("datasets:" + dataset.id);
    await form.getByRole("textbox", { name: "Draft name" }).fill(name);
    const savedDraft = page.waitForResponse(
        (r) =>
            r.url().endsWith("/training-drafts") &&
            r.request().method() === "POST",
    );
    await button("Save learning draft").click();
    expect((await (await savedDraft).json()).spec.source).toEqual({
        kind: "datasets",
        id: dataset.id,
    });
    await expect(
        page.getByRole("dialog", { name }).getByText("Saved draft"),
    ).toBeVisible();
    expect(writes).toHaveLength(1);
    expect(writes[0]).toMatch(/\/v1\/training-drafts$/);
});

test("checks the saved dataset before choosing a base model and stops at budget review", async ({
    page,
    request,
}) => {
    const name = uniqueName("grader");
    const { dataset } = await callApi<{ dataset: { id: string } }>(
        request,
        "/v1/data/demo",
        undefined,
        "POST",
    );
    await callApi(request, "/v1/training-drafts", {
        spec: {
            name,
            method: "sft",
            max_steps: 10,
            model_choice: null,
            source: { kind: "datasets", id: dataset.id },
        },
    });
    // Only the endpoint inventory is synthetic. The saved draft, grader and environment use the server.
    await page.route("**/v1/inference/endpoints", (route) =>
        route.fulfill({
            json: [
                {
                    enabled: true,
                    config: {
                        name: "baseline",
                        model: "local",
                        base_url: "http://localhost:9",
                        data_policy_ref: "synthetic",
                        tool_calling: "disabled",
                    },
                },
            ],
        }),
    );
    await openConnected(page, "/training");
    await openDrafts(page);
    const writes: string[] = [];
    page.on("request", (req) => {
        if (req.method() !== "GET")
            writes.push(req.method() + " " + new URL(req.url()).pathname);
    });
    await page.getByRole("button", { name: "Resume " + name }).click();
    const draft = page.getByRole("dialog", { name, exact: true });
    await expect(draft.getByText("No model selected")).toBeVisible();
    await draft.getByRole("button", { name: "Evaluate and compare" }).click();
    await expect(draft.getByText(/No benchmark runs saved/)).toBeVisible();
    expect(writes).toEqual([]);
    const checking = page.waitForResponse((r) =>
        r.url().endsWith("/eval-check"),
    );
    await draft.getByRole("button", { name: "Check evals" }).click();
    const report = await (await checking).json();
    expect(report).toMatchObject({
        dataset_id: dataset.id,
        split: "dev",
        model_requests: 0,
    });
    await expect(draft.getByText("Grader checked")).toBeVisible();
    const building = page.waitForResponse((r) =>
        r.url().endsWith("/v1/environments/from-dataset"),
    );
    await draft
        .getByRole("button", { name: "Compare models", exact: true })
        .click();
    const built = await building;
    expect(built.request().postDataJSON()).toEqual({
        dataset: dataset.id,
        approve_retained_copy: true,
    });
    expect(await built.json()).toMatchObject({
        dataset_id: dataset.id,
        files: { "dev.tasks.jsonl": report.dev_sha256 },
    });
    const form = page.getByRole("dialog", { name: "Benchmark models" });
    await expect(
        form.getByRole("button", { name: "Review budget" }),
    ).toBeVisible();
    await expect(
        form.getByText("Nothing runs until you approve the budget."),
    ).toBeVisible();
    expect(writes).toEqual([
        "POST /v1/data/datasets/" + dataset.id + "/eval-check",
        "POST /v1/environments/from-dataset",
    ]);
});

test("a saved draft takes a reviewed upload to a new revision without spending", async ({
    page,
    request,
}) => {
    const name = uniqueName("support");
    const spec = {
        name,
        method: "sft",
        max_steps: 42,
        model_choice: "support-model@v2",
        source: null,
    };
    const draft = await callApi<{ id: string; digest: string }>(
        request,
        "/v1/training-drafts",
        { spec },
    );
    const route = "/v1/training-drafts/" + draft.id;
    await openConnected(page, "/training");
    await openDrafts(page);
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    const writes: string[] = [];
    page.on("request", (req) => {
        if (req.method() !== "GET")
            writes.push(req.method() + " " + new URL(req.url()).pathname);
    });
    await button("Resume " + name).click();
    await button("Add examples").click();
    const flow = page.getByRole("region", { name: "Upload and train" });
    await expect(flow).toContainText(name);
    const rows = [
        "Order ID,Question,Approved answer",
        ...Array.from(
            { length: 60 },
            (_, i) => `ref-${Math.floor(i / 2)},Check item ${i},Accept ${i}`,
        ),
        "ref-0,Check item 0,Accept 0",
    ];
    await page.locator("#training-export").setInputFiles({
        name: "support.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(rows.join("\r\n")),
    });
    await expect(flow).toContainText("1 excluded");
    await page.getByLabel("Dataset name").fill(name);
    await page.getByLabel("Reviewer").fill("reviewer");
    await page.getByLabel("Approval reference").fill("Synthetic examples");
    await expect(button("Save and build evals")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /I reviewed these examples/ })
        .check();
    const saving = page.waitForResponse((r) =>
        r.url().endsWith("/v1/data/eval-suites"),
    );
    await button("Save and build evals").click();
    const { dataset } = await (await saving).json();
    await expect(flow).toContainText("Draft unchanged");
    await expect(
        flow.getByRole("heading", { name: "Review your draft" }),
    ).toBeFocused();
    await button("Review draft").click();
    const form = page.getByRole("dialog", { name: "Edit learning draft" });
    await expect(form.getByLabel("Reviewed data")).toHaveValue(
        "datasets:" + dataset.id,
    );
    await expect(form.getByLabel("Base model")).toHaveValue(spec.model_choice);
    expect(writes).toEqual(["POST /v1/data/eval-suites"]);
    const patch = page.waitForResponse(
        (r) => r.request().method() === "PATCH" && r.url().endsWith(route),
    );
    await button("Save learning draft").click();
    const response = await patch;
    expect(response.ok()).toBeTruthy();
    expect(response.request().postDataJSON()).toEqual({
        expected_digest: draft.digest,
        spec: { ...spec, source: { kind: "datasets", id: dataset.id } },
    });
    const detail = page.getByRole("dialog", { name, exact: true });
    await expect(detail.getByText("Revision 2")).toBeVisible();
    expect(writes).toEqual(["POST /v1/data/eval-suites", "PATCH " + route]);
    await page.reload();
    await connect(page);
    await openDrafts(page);
    await button("Resume " + name).click();
    await expect(detail.getByText("Revision 2")).toBeVisible();
    await expect(detail).toContainText(spec.model_choice);
    await expect(detail).toContainText(dataset.counts.train + " train");
    await expect(button("Add examples")).toHaveCount(0);
});

test("a preference dataset offers only matching empty drafts and respects a concurrent edit", async ({
    page,
    request,
}) => {
    const name = uniqueName("pairs");
    const { dataset } = await callApi<{ dataset: { id: string } }>(
        request,
        "/v1/data/eval-suites",
        {
            name,
            project: "workspace",
            approved_by: "reviewer",
            rights_ref: "Synthetic test",
            principals: ["test"],
            evidence_kind: "synthetic",
            approved_for_training_and_evaluation: true,
            approve_retained_copy: true,
            rows: Array.from({ length: 60 }, (_, i) => ({
                row: i + 1,
                group: (i + 1).toString(16).padStart(64, "0"),
                prompt: "Review order " + i,
                answer: "Ship " + i,
                rejected: "Hold " + i,
            })),
        },
    );
    const spec = {
        name,
        method: "dpo",
        max_steps: 72,
        model_choice: "team-preference-v1",
        source: null,
    };
    const draft = await callApi<{ id: string; digest: string }>(
        request,
        "/v1/training-drafts",
        { spec },
    );
    const route = "/v1/training-drafts/" + draft.id;
    const filled = await callApi<{ digest: string }>(
        request,
        "/v1/training-drafts",
        { spec: { ...spec, source: { id: dataset.id, kind: "datasets" } } },
    );
    const workflow = await callApi<{ digest: string }>(
        request,
        "/v1/training-drafts",
        { spec: { ...spec, method: "sft_env" } },
    );
    async function open() {
        await openConnected(page, "/data");
        await page.getByRole("tab", { name: /^Datasets/ }).click();
        await page
            .getByRole("button", { name: "Open " + name, exact: true })
            .click();
        const choices = page.getByLabel("Use a saved draft");
        await expect(choices).toBeVisible();
        for (const other of [filled, workflow])
            await expect(
                choices.locator('option[value="' + other.digest + '"]'),
            ).toHaveCount(0);
        return choices;
    }
    const choices = await open();
    const review = page.getByRole("button", {
        name: "Review draft",
        exact: true,
    });
    await expect(review).toBeDisabled();
    await expect(
        choices.locator('option[value="' + draft.digest + '"]'),
    ).toContainText(draft.id.slice(0, 8));
    await choices.selectOption(draft.digest);
    const changed = {
        ...spec,
        max_steps: 99,
        model_choice: "team-preference-v2",
    };
    const current = await callApi<{ digest: string }>(
        request,
        route,
        { expected_digest: draft.digest, spec: changed },
        "PATCH",
    );
    await review.click();
    await expect(notice(page, "This draft changed")).toBeVisible();
    const form = page.getByRole("dialog", { name: "Edit learning draft" });
    await expect(form).toHaveCount(0);
    await (await open()).selectOption(current.digest);
    await review.click();
    await expect(form.getByLabel("Reviewed data")).toHaveValue(
        "datasets:" + dataset.id,
    );
    await expect(form.getByLabel("Base model")).toHaveValue(
        changed.model_choice,
    );
    const patch = page.waitForResponse(
        (r) => r.request().method() === "PATCH" && r.url().endsWith(route),
    );
    await form.getByRole("button", { name: "Save learning draft" }).click();
    expect((await (await patch).json()).spec).toEqual({
        ...changed,
        source: { kind: "datasets", id: dataset.id },
    });
    await expect(
        page.getByRole("dialog", { name, exact: true }).getByText("Revision 3"),
    ).toBeVisible();
});

test("a reward draft needs rejected answers and a fresh approval before storing any examples", async ({
    page,
    request,
}) => {
    const name = uniqueName("reward");
    await callApi(request, "/v1/training-drafts", {
        spec: { name, method: "reward" },
    });
    await openConnected(page, "/training");
    await openDrafts(page);
    const writes: string[] = [];
    page.on("request", (r) => {
        if (r.method() !== "GET") writes.push(r.method());
    });
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Resume " + name).click();
    await button("Add examples").click();
    const rows = [
        "Order ID,Question,Approved answer,Alternate",
        ...Array.from(
            { length: 60 },
            (_, i) => `ref-${i},Check item ${i},Accept ${i},Return ${i}`,
        ),
    ];
    await page.locator("#training-export").setInputFiles({
        name: "reward.csv",
        mimeType: "text/csv",
        buffer: Buffer.from(rows.join("\n")),
    });
    await page.getByLabel("Dataset name").fill(name);
    await page.getByLabel("Reviewer").fill("reviewer");
    await page.getByLabel("Approval reference").fill("Synthetic examples");
    const approval = page.getByRole("checkbox", {
        name: /I reviewed these examples/,
    });
    const rejected = page.getByRole("combobox", { name: /Rejected answer/ });
    await rejected.selectOption("");
    await expect(
        page.getByText(/Select the rejected answer column/),
    ).toBeVisible();
    await approval.check();
    const save = button("Save and build evals");
    await expect(save).toBeDisabled();
    await rejected.selectOption("Alternate");
    await expect(approval).not.toBeChecked();
    await expect(save).toBeDisabled();
    await approval.check();
    await expect(save).toBeEnabled();
    expect(writes).toEqual([]);
});
