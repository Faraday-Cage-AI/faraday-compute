import { trainedModel } from "../models/testing/fixtures.ts";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { schemas } from "#lib/features/plans/testing/fixtures.ts";
import {
    openNewLearningDraft,
    openManagedRun,
} from "#lib/features/training/open.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import PreviewTable from "./preview-table.svelte";
import ArtifactView from "./artifact-view.svelte";
import { openArtifact } from "./open.ts";
import {
    dataset,
    datasetId,
    datasetManifest,
    digestOf,
    fileResponse,
    preview,
    requested,
    snapshot,
    snapshotId,
    snapshotManifest,
} from "./testing/fixtures.ts";
import type { ArtifactManifest } from "./types.ts";
import { endpoint } from "../environments/comparisons/testing/fixtures.ts";

vi.mock("#lib/features/training/open.ts", () => ({
    openManagedRun: vi.fn(),
    openNewLearningDraft: vi.fn(() => true),
}));

beforeEach(() => {
    gotoCalls.length = 0;
    vi.mocked(openNewLearningDraft).mockClear();
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const evalRows = '{"id":"1","input":"Where?","expected":"Shipped"}\n';

const checkpoint = (letter: string) => ({
    ...trainedModel(letter),
    name: "Shipping",
    source: { kind: "datasets", id: datasetId },
});
const checkpointPath =
    "/v1/trained-models?dataset_id=" + datasetId + "&kind=causal-lm&limit=4";
const inventory = (items: unknown[], more = {}) => ({
    query: "",
    filters: { dataset_id: datasetId, kind: "causal-lm" },
    items,
    next_cursor: null,
    errors: [],
    ...more,
});

interface Options {
    checkpoints?: unknown[];
    kind?: "datasets" | "snapshots";
    scores?: unknown[];
    manifest?: ArtifactManifest;
    files?: Record<string, string>;
}

async function show({
    kind = "datasets",
    manifest = datasetManifest(),
    files = {},
    scores = [],
    checkpoints = [checkpoint("a"), checkpoint("b")],
}: Options = {}) {
    const h = connectHarness(createHarness(), {
        artifacts: [snapshot(), dataset()],
    });
    h.studio.schemas = schemas();
    const id = manifest.id;
    const base = `/v1/data/artifacts/${kind}/${id}`;
    h.route = async (url) => {
        if (
            url ===
            `/v1/environments/datasets/${id}/benchmarks?offset=0&limit=10`
        )
            return h.response(200, {
                dataset_id: id,
                items: scores,
                model_requests_made: 0,
                next_offset: null,
            });
        if (url === checkpointPath)
            return h.response(200, inventory(checkpoints));
        if (url === base) return h.response(200, manifest);
        if (url.startsWith(`${base}/files/`)) {
            const name = decodeURIComponent(url.slice(base.length + 7));
            return fileResponse(files[name] ?? "");
        }
        if (url === `/v1/data/snapshots/${snapshotId}/preview`)
            return h.response(200, preview());
        return h.normal(url);
    };
    openArtifact(h.studio, { kind, id });
    const context = studioContext(h.studio);
    render(ArtifactView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
    await expect
        .element(page.getByRole("heading", { name: "Files" }))
        .toBeVisible();
    return h;
}

const download = (name: string) =>
    page.getByRole("button", { name: `Download ${name}` });

it("titles the dataset from its manifest and shows its counts, checks and lineage", async () => {
    const h = await show();

    expect(h.studio.detail?.title).toBe("support-evals");
    expect(h.studio.detail?.label).toBe("Dataset");
    expect(h.studio.selected).toMatchObject({
        type: "artifact",
        kind: "datasets",
        id: datasetId,
    });
    await expect
        .element(page.getByText("12 / 4 / 3", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Group overlap", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Prompt overlap", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Exact text", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("note"))
        .toHaveTextContent("Imported independently of reviewed traces.");
    for (const name of [
        "manifest.json",
        "train.sft.jsonl",
        "test.eval.jsonl",
        "lineage.jsonl",
    ])
        await expect.element(download(name)).toBeEnabled();

    await page.getByRole("button", { name: "orders", exact: true }).click();
    expect(h.studio.detail).toMatchObject({
        key: `artifact:snapshots:${snapshotId}`,
        title: "orders",
        label: "Source snapshot",
    });
});

it("downloads training and evaluation files only when their hash matches", async () => {
    const files = {
        "test.eval.jsonl": evalRows,
        "lineage.jsonl": "changed\n",
        "manifest.json": "{}\n",
    };
    const h = await show({
        manifest: datasetManifest({
            files: {
                "test.eval.jsonl": await digestOf(evalRows),
                "lineage.jsonl": "4".repeat(64),
            },
        }),
        files,
    });

    await download("test.eval.jsonl").click();
    await expect.poll(() => h.downloads.length).toBe(1);
    expect(h.downloads[0].filename).toBe("test.eval.jsonl");
    expect(await h.downloads[0].blob.text()).toBe(evalRows);
    expect(h.studio.notice.message).toBe("Export prepared: test.eval.jsonl");
    expect(
        requested(
            h,
            `/v1/data/artifacts/datasets/${datasetId}/files/test.eval.jsonl`,
        ),
    ).toBe(true);

    await download("lineage.jsonl").click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Downloaded file failed verification. Nothing was saved.");
    expect(h.studio.notice.error).toBe(true);
    expect(h.downloads).toHaveLength(1);

    await download("manifest.json").click();
    await expect.poll(() => h.downloads.length).toBe(2);
    expect(h.downloads[1].filename).toBe("manifest.json");
});

it("verifies the manifest and file hashes again on request", async () => {
    const h = await show();
    const path = `/v1/data/artifacts/datasets/${datasetId}`;
    expect(h.calls.filter((c) => c.path === path)).toHaveLength(1);

    await page.getByRole("button", { name: "Verify integrity" }).click();

    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Manifest and file hashes verified.");
    expect(h.calls.filter((c) => c.path === path)).toHaveLength(2);
});

it("evaluating the dataset fills the exact evaluation file path and hash", async () => {
    const sha = "3".repeat(64);
    const h = await show();

    await page.getByRole("button", { name: "Evaluate this dataset" }).click();

    const form = page.getByRole("dialog", { name: "New evaluation" });
    await expect.element(form).toBeVisible();
    const values = () => h.studio.form?.state?.values ?? {};
    await expect.poll(() => values().dataset_sha256).toBe(sha);
    expect(values()).toMatchObject({
        prepared_dataset: datasetId,
        dataset_path: `/datasets/${datasetId}/test.eval.jsonl`,
    });
});

it("training with the examples opens a learning draft for this dataset", async () => {
    const h = await show();

    await page
        .getByRole("button", { name: "Train with these examples" })
        .click();

    expect(openNewLearningDraft).toHaveBeenCalledWith(h.studio, {
        datasetId,
    });
    await expect
        .element(
            page.getByText(
                "Compare the base model first. Training can wait if it already passes.",
            ),
        )
        .toBeVisible();
});

it("a blocked source keeps its counts and disables downloads, evaluation and training", async () => {
    const h = await show({
        manifest: datasetManifest({
            source_eligibility: {
                state: "blocked",
                usable: false,
                reason: "A source trace was withdrawn.",
                traces: [{ id: "tr-1", state: "withdrawn" }],
            },
        }),
    });

    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("A source trace was withdrawn.");
    await expect
        .element(page.getByText("12 / 4 / 3", { exact: true }))
        .toBeVisible();
    for (const control of [
        download("manifest.json"),
        download("test.eval.jsonl"),
        page.getByRole("button", { name: "Evaluate this dataset" }),
        page.getByRole("button", { name: "Train with these examples" }),
    ]) {
        await expect.element(control).toBeDisabled();
        await expect
            .element(control)
            .toHaveAttribute(
                "title",
                "Review source permissions before using this copy",
            );
    }
    await expect
        .element(page.getByRole("button", { name: "Verify integrity" }))
        .toBeEnabled();
    expect(openNewLearningDraft).not.toHaveBeenCalled();
    expect(h.downloads).toEqual([]);
});

it("a source snapshot shows its records and preview and prepares examples from it", async () => {
    const h = await show({ kind: "snapshots", manifest: snapshotManifest() });

    expect(h.studio.detail?.title).toBe("orders");
    expect(h.studio.detail?.label).toBe("Source snapshot");
    await expect
        .element(page.getByText("erp_jsonl", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("cell", { name: "Where is order 7?" }))
        .toBeVisible();
    await expect.element(download("records.jsonl")).toBeEnabled();

    await page.getByRole("button", { name: "Prepare these examples" }).click();
    const form = page.getByRole("dialog", { name: "Build dataset" });
    await expect
        .element(form.getByRole("checkbox", { name: /^orders · / }))
        .toBeChecked();
});

it("says when the artifact fails verification", async () => {
    const h = connectHarness(createHarness());
    h.route = async (url) =>
        url.startsWith("/v1/data/artifacts/")
            ? h.response(422, {
                  detail: "Artifact file integrity check failed",
              })
            : h.normal(url);
    openArtifact(h.studio, { kind: "datasets", id: datasetId });
    render(ArtifactView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });

    await expect
        .element(page.getByText("This artifact could not be verified."))
        .toBeVisible();
    await expect
        .element(page.getByText("Artifact file integrity check failed"))
        .toBeVisible();
    expect(h.studio.detail?.title).toBe("Artifact");
});

it("keeps dataset history readable after losing permission to run benchmarks", async () => {
    const h = await show();
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await expect.element(button("Check evals")).toBeVisible();
    h.studio.workspace!.workspace_role = "viewer";
    for (const name of [
        "Check evals",
        "Compare models",
        "Evaluate this dataset",
        "Train with these examples",
    ]) {
        await expect.element(button(name)).not.toBeInTheDocument();
    }
    await expect
        .element(page.getByRole("region", { name: "Model results" }))
        .toBeVisible();
});

it("renders untrusted names, approvals and files as text", async () => {
    const h = await show({
        manifest: datasetManifest({
            spec: { name: "<i>evals</i>", metric: "exact_match" },
            sources: [
                {
                    id: snapshotId,
                    name: "<b>orders</b>",
                    policy: {
                        approved_by: "<img src=x onerror=alert(1)>",
                        allowed_uses: ["training"],
                        rights_ref: "<script>x</script>",
                    },
                },
            ],
        }),
    });

    expect(h.studio.detail?.title).toBe("<i>evals</i>");
    await expect
        .element(page.getByRole("button", { name: "<b>orders</b>" }))
        .toBeVisible();
    await page
        .getByRole("button", { name: "Data permissions & sources" })
        .click();
    await expect
        .element(
            page.getByText(
                "Approved by <img src=x onerror=alert(1)> · training",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByText("<script>x</script>", { exact: true }))
        .toBeVisible();
    expect(document.querySelector("img, b, i")).toBeNull();
});

const run = {
    id: "run-one",
    split: "test",
    split_size: 37,
    unique_tasks: 37,
    comparison_group: "abc",
    metric: "exact_match",
    grader: "grader-one",
    status: "completed",
    repetitions: 1,
    created_at: "2026-12-18T09:30:00Z",
    rows: [
        {
            endpoint: "endpoint-1",
            model: "Order checker",
            revision: "v1",
            complete: true,
            passed: 36,
            planned_cases: 37,
            completed_cases: 37,
            pass_rate: 36 / 37,
            p50_ms: 101,
            p95_ms: 202,
            tokens: 900,
            recorded_usd: "0.18",
            usd_per_correct: "0.005",
            warmup_trials: 0,
        },
    ],
};

it("groups matching runs, keeps partial scores separate and opens the exact missed tasks", async () => {
    const h = await show({
        scores: [
            run,
            {
                ...run,
                id: "run-two",
                rows: [
                    {
                        ...run.rows[0],
                        model: "Reference",
                        passed: 37,
                        pass_rate: 1,
                    },
                ],
            },
            {
                ...run,
                id: "run-three",
                comparison_group: "def",
                status: "stopped",
                unique_tasks: 10,
                rows: [
                    {
                        ...run.rows[0],
                        model: "Interrupted",
                        complete: false,
                        passed: 1,
                        completed_cases: 2,
                        planned_cases: 10,
                        pass_rate: null,
                        recorded_usd: null,
                        estimated_tokens_usd: null,
                        usd_per_correct: null,
                    },
                ],
            },
        ],
    });
    await expect.element(page.getByText("97.3%")).toBeVisible();
    expect(
        page.getByRole("table", { name: "Saved scores" }).elements(),
    ).toHaveLength(2);
    await expect
        .element(page.getByText("Incomplete · 2 finished"))
        .toBeVisible();
    await expect.element(page.getByText("Unconfirmed")).toBeVisible();
    const first = () =>
        page
            .getByRole("table", { name: "Saved scores" })
            .elements()
            .map((table) => table.querySelector("tbody tr")?.textContent);
    expect(first()[0]).toContain("Order checker");
    await page
        .getByRole("combobox", { name: "Sort saved scores" })
        .selectOptions("pass_rate");
    expect(first()[0]).toContain("Reference");
    expect(first()[1]).toContain("Interrupted");
    await page.getByRole("button", { name: "1 missed" }).click();
    expect(h.studio.detail).toMatchObject({
        view: "environment-report",
        params: { id: run.id, missed: "endpoint-1" },
    });
});

it("switches the price order without another request and keeps totals visible", async () => {
    const row = {
        ...run.rows[0],
        warmup_trials: 1,
        passed: 4,
        planned_cases: 4,
        completed_cases: 4,
        pass_rate: 1,
    };
    const h = await show({
        scores: [
            {
                ...run,
                rows: [
                    {
                        ...row,
                        model: "Small",
                        endpoint: "small",
                        recorded_usd: "0.036",
                        usd_per_correct: "0.009",
                        warmup_usd: "0.028",
                        measured_usd: "0.008",
                        measured_usd_per_correct: "0.002",
                    },
                    {
                        ...row,
                        model: "Large",
                        endpoint: "large",
                        recorded_usd: "0.02",
                        usd_per_correct: "0.005",
                        warmup_usd: "0.004",
                        measured_usd: "0.016",
                        measured_usd_per_correct: "0.004",
                    },
                ],
            },
        ],
    });
    const table = page.getByRole("table", { name: "Saved scores" });
    await expect.element(table).toBeVisible();
    const first = () => table.element().querySelector("tbody tr")?.textContent;
    const calls = h.calls.length;
    await page
        .getByRole("combobox", { name: "Sort saved scores" })
        .selectOptions("usd_per_correct");
    expect(first()).toContain("Large");
    const basis = page.getByRole("combobox", { name: "Request costs" });
    await basis.selectOptions("measured");
    for (const text of [
        "Small",
        "$0.008",
        "Total $0.036",
        "$0.002",
        "With warm-up $0.009",
    ])
        expect(first()).toContain(text);
    await basis.selectOptions("all");
    expect(first()).toContain("Large");
    expect(first()).not.toContain("With warm-up");
    expect(h.calls).toHaveLength(calls);
});

it("shows original grades outside standalone scores and pins a same-name pair in click order", async () => {
    const h = await show({
        checkpoints: [
            checkpoint("a"),
            {
                ...checkpoint("b"),
                evaluation: { passed: 3, total: 5, gate_passed: false },
            },
        ],
    });
    const scores = page.getByRole("region", { name: "Training scores" });
    await expect.element(scores.getByText("4 / 4 · Gate passed")).toBeVisible();
    await expect.element(scores.getByText("3 / 5 · Gate failed")).toBeVisible();
    expect(scores.element().textContent).toContain("aaaaaaaa");
    expect(scores.element().textContent).toContain("bbbbbbbb");
    expect(
        page.getByRole("table", { name: "Saved scores" }).elements(),
    ).toHaveLength(0);
    await scores.getByRole("button", { name: "View run" }).first().click();
    expect(openManagedRun).toHaveBeenCalledWith(h.studio, {
        id: checkpoint("a").id,
    });
    await page.getByRole("button", { name: "Compare checkpoints" }).click();
    expect(h.studio.detail).toMatchObject({
        view: "compare-models",
        params: {
            dataset: datasetId,
            id: checkpoint("b").id,
            candidate: checkpoint("a").id,
        },
    });
    expect(h.calls.some((c) => c.options.method === "POST")).toBe(false);
});

it("labels independent grades, shows mismatched limits and opens the right receipt", async () => {
    const recovered = (letter: string, child: string, cap: number) => ({
        ...checkpoint(letter),
        phase: "failed",
        evaluation: null,
        evaluation_run_id: checkpoint(child).id,
        recheck_score: {
            run_id: checkpoint(child).id,
            passed: 14,
            total: 14,
            gate_passed: true,
            max_tokens: cap,
        },
    });
    const h = await show({
        checkpoints: [
            recovered("a", "c", 32),
            recovered("b", "d", 256),
            {
                ...recovered("e", "c", 128),
                evaluation_run_id: checkpoint("f").id,
            },
        ],
    });
    await expect.element(page.getByText(/Output limits differ/)).toBeVisible();
    expect(
        page.getByText("Recheck · 14 / 14 · Gate passed").elements(),
    ).toHaveLength(2);
    await expect.element(page.getByText("32 output tokens max")).toBeVisible();
    await expect.element(page.getByText("256 output tokens max")).toBeVisible();
    expect(page.getByText("128 output tokens max").elements()).toHaveLength(0);
    await expect.element(page.getByText("Recheck available")).toBeVisible();
    await page.getByRole("button", { name: "View recheck" }).first().click();
    expect(openManagedRun).toHaveBeenLastCalledWith(h.studio, {
        id: checkpoint("c").id,
    });
    await page.getByRole("button", { name: "View run" }).first().click();
    expect(openManagedRun).toHaveBeenLastCalledWith(h.studio, {
        id: checkpoint("a").id,
    });
    expect(h.calls.some((c) => c.options.method === "POST")).toBe(false);
});

it("rejects a different source, retries independently and never ranks partial scores", async () => {
    const h = await show({
        scores: [run],
        checkpoints: [
            {
                ...checkpoint("a"),
                source: { kind: "datasets", id: "f".repeat(64) },
            },
        ],
    });
    await expect
        .element(page.getByText(/Couldn’t load training scores/))
        .toBeVisible();
    await expect.element(page.getByText("97.3%")).toBeVisible();
    expect(page.getByText(/Gate passed/).elements()).toHaveLength(0);
    const route = h.route;
    h.route = async (path, options) =>
        path === checkpointPath
            ? h.response(
                  200,
                  inventory(
                      [
                          {
                              ...checkpoint("a"),
                              evaluation: {
                                  passed: 5,
                                  total: 1,
                                  gate_passed: true,
                              },
                          },
                          {
                              ...checkpoint("b"),
                              phase: "failed",
                              evaluation: null,
                              evaluation_run_id: checkpoint("c").id,
                          },
                      ],
                      { next_cursor: 5, errors: [{}] },
                  ),
              )
            : route(path, options);
    await page.getByRole("button", { name: "Retry checkpoints" }).click();
    await expect.element(page.getByText("Score unavailable")).toBeVisible();
    await expect
        .element(page.getByText(/Some checkpoints couldn’t be verified/))
        .toBeVisible();
    await page.getByRole("button", { name: "View recheck" }).click();
    expect(openManagedRun).toHaveBeenCalledWith(h.studio, {
        id: checkpoint("c").id,
    });
    await page.getByRole("button", { name: "Compare checkpoints" }).click();
    expect(h.studio.detail?.params).toEqual({ dataset: datasetId });
    expect(h.calls.some((c) => c.options.method === "POST")).toBe(false);
});

it("clears revoked scores and opens only the current dataset after a fresh read", async () => {
    const h = await show({ scores: [run] });
    const open = page.getByRole("button", { name: "Compare checkpoints" });
    await expect.element(page.getByText("97.3%")).toBeVisible();
    const route = h.route;
    h.route = async (path, options) =>
        path.includes("/benchmarks?")
            ? h.response(403, { detail: "Access changed" })
            : route(path, options);
    await page.getByRole("button", { name: "Refresh results" }).click();
    await expect
        .element(page.getByText(/Couldn’t load the latest results/))
        .toBeVisible();
    await expect.element(page.getByText("97.3%")).not.toBeInTheDocument();
    await expect.element(open).not.toBeInTheDocument();
    h.route = route;
    await page.getByRole("button", { name: "Retry", exact: true }).click();
    await expect.element(page.getByText("97.3%")).toBeVisible();
    await open.click();
    expect(h.studio.detail).toMatchObject({
        view: "compare-models",
        params: { dataset: datasetId },
    });
    expect(h.calls.some((c) => c.options.method === "POST")).toBe(false);
});

it("removes saved scores when the workspace changes", async () => {
    const h = await show({ scores: [run] });
    await expect.element(page.getByText("97.3%")).toBeVisible();
    h.studio.disconnect(false);
    await expect.element(page.getByText("97.3%")).not.toBeInTheDocument();
});

it("keeps repeated group hashes out of the preview but makes exact values recoverable", async () => {
    const group = "a".repeat(64);
    const props = preview({
        sample: [
            { input: "Check a shipment", entity: group },
            { input: "Check again", entity: group },
            { input: "A different group", entity: "b".repeat(64) },
        ],
    });
    const { container } = await render(PreviewTable, {
        props: { preview: props },
    });
    await expect.element(page.getByText("Check a shipment")).toBeVisible();
    expect(container.textContent).not.toContain(group);
    expect(page.getByText("#1", { exact: true }).elements()).toHaveLength(2);
    await expect.element(page.getByText("#2", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Show original IDs" }).click();
    expect(container.textContent).toContain(group);
    await page.getByRole("button", { name: "Hide original IDs" }).click();
    expect(container.textContent).not.toContain(group);
    expect(props.sample[0].entity).toBe(group);
});
it("compares saves in the same group, resets on swap and hides stale deltas", async () => {
    const h = await show({
        scores: [
            {
                ...run,
                rows: [
                    {
                        ...run.rows[0],
                        recorded_usd: "0.000018",
                        usd_per_correct: "0.000000500000",
                    },
                ],
            },
            {
                ...run,
                id: "run-two",
                rows: [
                    {
                        ...run.rows[0],
                        endpoint: "endpoint-2",
                        revision: "v2",
                        recorded_usd: "0.000009",
                        usd_per_correct: "0.000000250000",
                        requests_per_minute: 9,
                        tokens: 945,
                        p50_ms: null,
                        p95_ms: null,
                    },
                ],
            },
        ],
    });
    const seen: string[] = [];
    const base =
        "/v1/environments/datasets/" + datasetId + "/benchmarks/changes?";
    const original = h.route;
    h.route = async (path, ...args) => {
        if (!path.startsWith(base)) return original!(path, ...args);
        seen.push(path);
        const params = new URLSearchParams(path.slice(base.length));
        return h.response(200, {
            dataset_id: datasetId,
            comparison_group: "abc",
            model_requests_made: 0,
            ...Object.fromEntries(params),
            unique_tasks: 37,
            trials: 37,
            counts: { regressed: 1, fixed: 1, both_missed: 0, both_passed: 35 },
            ...(params.get("baseline") === "endpoint-1"
                ? {
                      cost_scope: "recorded_model_charges",
                      baseline_requests_per_minute: null,
                      candidate_requests_per_minute: 9,
                      metrics: {
                          pass_rate: {
                              baseline: 36 / 37,
                              candidate: 36 / 37,
                              delta: 0,
                          },
                          p50_ms: {
                              baseline: 101,
                              candidate: null,
                              delta: null,
                          },
                          p95_ms: {
                              baseline: 202,
                              candidate: null,
                              delta: null,
                          },
                          tokens: { baseline: 900, candidate: 945, delta: 45 },
                          recorded_usd: {
                              baseline: "0.000018",
                              candidate: "0.000009",
                              delta: "-0.000009",
                          },
                          usd_per_correct: {
                              baseline: "0.000000500000",
                              candidate: "0.000000250000",
                              delta: "-0.000000250000",
                          },
                      },
                  }
                : {}),
            items: [
                {
                    category: "regressed",
                    task_id: "case-4",
                    repetition: 1,
                    before: "passed",
                    after: "incorrect",
                },
                {
                    category: "fixed",
                    task_id: "case-7",
                    repetition: 1,
                    before: "incorrect",
                    after: "passed",
                },
            ],
        });
    };
    const history = page.getByRole("table", { name: "Saved scores" });
    await expect
        .element(history.getByText("$0.0000005", { exact: true }))
        .toBeVisible();
    await expect
        .element(history.getByText("$0.00000025", { exact: true }))
        .toBeVisible();
    await expect
        .element(history.getByText("Limit 9 requests/min"))
        .toBeVisible();
    await page.getByText("Compare task outcomes").click();
    expect(seen).toEqual([]);
    const compare = () =>
        page.getByRole("button", { name: "Show changes" }).click();
    await compare();
    const view = () => page.getByRole("region", { name: "Task changes" });
    await expect.element(view()).toHaveTextContent("1 fixed · 1 regressed");
    const changes = page.getByRole("table", {
        name: "Candidate minus baseline",
    });
    await expect
        .element(view())
        .toHaveTextContent("Baseline unpaced · Candidate 9 requests/min");
    await expect
        .element(changes.getByText("$0.0000005", { exact: true }))
        .toBeVisible();
    await expect
        .element(changes.getByText("$0.00000025", { exact: true }))
        .toBeVisible();
    await expect.element(changes.getByText("−$0.00000025")).toBeVisible();
    await expect.element(changes.getByText("Same")).toBeVisible();
    expect(changes.getByText("—", { exact: true }).elements()).toHaveLength(4);
    await page
        .getByRole("combobox", { name: "Sort saved scores" })
        .selectOptions("tokens");
    await expect.element(changes.getByText("+45")).toBeVisible();
    expect(seen).toEqual([
        base +
            "run_id=run-one&baseline=endpoint-1&candidate_run_id=run-two&candidate=endpoint-2",
    ]);
    await view().getByText("Regressed (1)").click();
    await expect.element(view().getByText("case-4")).toBeVisible();
    await page.getByRole("button", { name: "Swap models" }).click();
    await expect.element(view()).not.toBeInTheDocument();
    await compare();
    await expect.element(view()).toBeVisible();
    // Earlier operators can still return just the task outcomes.
    await expect.element(changes).not.toBeInTheDocument();
    expect(seen[1]).toBe(
        base +
            "run_id=run-two&baseline=endpoint-2&candidate_run_id=run-one&candidate=endpoint-1",
    );
    h.studio.disconnect(false);
    await expect.element(view()).not.toBeInTheDocument();
});

it("requires confirmation before withdrawing a reviewed upload and blocks new use", async () => {
    const h = await show({
        manifest: datasetManifest({
            reviewed_upload: true,
            withdrawal_supported: true,
        }),
    });
    const action = "/v1/data/datasets/" + datasetId + "/withdraw";
    h.route = async (path) =>
        path === action
            ? h.response(200, {
                  id: datasetId,
                  source_eligibility: {
                      state: "blocked",
                      usable: false,
                      reason: "Upload approval withdrawn.",
                  },
              })
            : h.normal(path);
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Data permissions & sources").click();
    await button("Withdraw upload approval").click();
    await button("Keep approval").click();
    expect(h.calls.some((c) => c.path === action)).toBe(false);
    await button("Withdraw upload approval").click();
    await expect
        .element(page.getByText("Active managed runs using this source"))
        .toBeVisible();
    await button("Confirm withdrawal").click();
    await expect.element(button("Evaluate this dataset")).toBeDisabled();
    await expect.element(button("Train with these examples")).toBeDisabled();
    await expect.element(download("train.sft.jsonl")).toBeDisabled();
    await expect
        .element(button("Withdraw upload approval"))
        .not.toBeInTheDocument();
    const posts = h.calls.filter((c) => c.path === action);
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0].options.body))).toEqual({
        snapshot_id: snapshotId,
        confirm_withdrawal_and_stop: true,
    });
});

it("explains a blocked source without loading its preview", async () => {
    const manifest = snapshotManifest();
    manifest.source_eligibility = {
        state: "blocked",
        usable: false,
        reason: "Withdrawn",
    };
    const h = await show({ kind: "snapshots", manifest });
    await expect.element(page.getByText(/Preview unavailable/)).toBeVisible();
    expect(h.calls.some((c) => c.path.endsWith("/preview"))).toBe(false);
});

it("does not show another source's impact and lets operators retry a partial scan", async () => {
    const h = await show({
        manifest: datasetManifest({
            reviewed_upload: true,
            withdrawal_supported: true,
        }),
    });
    let attempts = 0;
    const path = "/v1/data/datasets/" + datasetId + "/impact";
    h.route = async (url) =>
        url === path
            ? h.response(200, {
                  dataset_id: datasetId,
                  snapshot_id: ++attempts === 1 ? "wrong" : snapshotId,
                  approved_by: "operator",
                  checked_at: "2026-02-03T04:02:01Z",
                  datasets: [{ id: datasetId }],
                  environments: [],
                  managed_runs: [
                      {
                          id: "e".repeat(32),
                          name: "Priority orders",
                          phase: "serving",
                          endpoint: "managed-one",
                          requires_review: true,
                          checkpoint_sha256: "a".repeat(64),
                      },
                  ],
                  errors: ["Some datasets could not be checked."],
                  download_authorizations: [],
              })
            : h.normal(url);
    const button = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await button("Data permissions & sources").click();
    expect(attempts).toBe(0);
    await button("Review source use").click();
    await expect
        .element(page.getByText("Couldn’t check which runs"))
        .toBeVisible();
    await expect.element(button("Download report")).not.toBeInTheDocument();
    await button("Check again").click();
    await expect.element(page.getByText("Incomplete report.")).toBeVisible();
    await expect
        .element(button("Priority orders · serving · managed-one"))
        .toBeVisible();
    await expect.element(button("Download report")).toBeVisible();
    await button("Priority orders · serving · managed-one").click();
    expect(openManagedRun).toHaveBeenCalledWith(h.studio, {
        id: "e".repeat(32),
    });
    expect(attempts).toBe(2);
    expect(h.calls.some((c) => c.path.endsWith("/withdraw"))).toBe(false);
});

async function previewFlow(aws = false) {
    const h = await show();
    h.studio.endpoints = ["current", "new"].map((name) =>
        endpoint(name, aws ? { aws: { service: "bedrock" } } : {}, {
            enabled: true,
        }),
    );
    const base = "/v1/data/datasets/" + datasetId;
    const pin = "c".repeat(64);
    const requests: { path: string; body: Record<string, unknown> }[] = [];
    const route = h.route;
    const changes: Record<string, unknown> = {};
    h.route = async (path, options) => {
        if (path === "/v1/environments")
            return h.response(200, { items: [], errors: [], truncated: false });
        if (!path.startsWith(base + "/benchmark-")) return route(path, options);
        const body = JSON.parse(String(options.body));
        requests.push({ path, body });
        const summary = {
            practice: false,
            dataset_id: datasetId,
            dev_sha256: pin,
            evidence_kind: "customer",
            counts: { train: 12, dev: 4, test: 3 },
            group_counts: { train: 12, dev: 4, test: 3 },
            metric: "exact_match",
            split: "dev",
            model_requests: 0,
            engine: "recorded",
            harbor: null,
            controls: {
                checked: 4,
                correct_accepted: 4,
                wrong_rejected: 4,
                constant_hits: 1,
                distinct_train_answers: 2,
                distinct_dev_answers: 2,
            },
        };
        const shared = {
            spec: body.benchmark,
            partition_size: 4,
            unique_tasks_per_model: 4,
            maximum_model_requests: 4 * body.benchmark.models.length,
        };
        if (path === base + "/benchmark-preview") {
            return h.response(200, {
                ...summary,
                estimate: {
                    ...shared,
                    maximum_hold_usd: "0.080000",
                    retained: false,
                    reserved: false,
                    issues: [],
                    worker_accepting: true,
                    ...changes,
                },
            });
        }
        const environment_id = "e".repeat(64);
        return h.response(200, {
            ...summary,
            environment_id,
            plan: {
                ...shared,
                environment_id,
                approval_digest: "d".repeat(64),
            },
        });
    };
    await page
        .getByRole("switch", { name: "Compare models and costs" })
        .click();
    await page
        .getByRole("combobox", { name: "Current model" })
        .selectOptions("current");
    await page
        .getByRole("combobox", { name: "Compare against" })
        .selectOptions("new");
    return {
        h,
        requests,
        changes,
        base,
        pin,
        preview: page.getByRole("button", {
            name: "Preview cost",
            exact: true,
        }),
        save: page.getByRole("button", {
            name: "Save for review",
            exact: true,
        }),
    };
}

it("prices the selected models before retention and keeps the verified split when saving", async () => {
    const { h, requests, base, pin, preview, save } = await previewFlow();
    await preview.click();
    await expect.element(page.getByText("$0.08 maximum hold")).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Check AWS access" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("region", { name: "Benchmark estimate" }))
        .toHaveTextContent(
            "4 of 4 development tasks per model · up to 8 calls",
        );
    const benchmark = {
        models: ["current", "new"],
        protocol: "direct_answer",
        split: "dev",
        max_cases: 5,
        max_requests: 10,
        task_deadline_ms: 2000,
    };
    expect(requests).toEqual([
        { path: base + "/benchmark-preview", body: { benchmark } },
    ]);
    const deadline = page.getByLabelText("Time per task (ms)");
    await deadline.fill("1500");
    await expect.element(save).not.toBeInTheDocument();
    await deadline.fill("2000");
    await expect.element(save).not.toBeInTheDocument();
    await deadline.fill("1500");
    await preview.click();
    await save.click();
    await expect
        .element(page.getByRole("button", { name: "Review benchmark" }))
        .toBeEnabled();
    expect(requests).toHaveLength(3);
    expect(requests[2]).toEqual({
        path: base + "/benchmark-plan",
        body: {
            benchmark: { ...benchmark, task_deadline_ms: 1500 },
            expected_dev_sha256: pin,
            approve_retained_copy: true,
        },
    });
    expect(
        h.calls.some(
            (call) =>
                call.path.endsWith("/runs") && call.options.method === "POST",
        ),
    ).toBe(false);
});

it("explains unavailable funding and rejects a partial or stale estimate", async () => {
    const { changes, preview, save, requests } = await previewFlow();
    changes.maximum_hold_usd = null;
    changes.worker_accepting = false;
    changes.issues = [
        {
            code: "missing_budget",
            message: "Attach a budget.",
            endpoint: "new",
        },
    ];
    await preview.click();
    await expect.element(page.getByText("Budget needed")).toBeVisible();
    await expect
        .element(page.getByRole("region", { name: "Benchmark estimate" }))
        .toHaveTextContent("new · Attach a budget.");
    await expect.element(page.getByText(/worker is unavailable/)).toBeVisible();
    changes.maximum_hold_usd = "0.000000";
    await preview.click();
    await expect
        .element(page.getByText(/evaluation check is incomplete/))
        .toBeVisible();
    await expect.element(save).not.toBeInTheDocument();
    changes.issues = [];
    changes.maximum_model_requests = 7;
    await preview.click();
    await expect
        .element(page.getByText(/evaluation check is incomplete/))
        .toBeVisible();
    await expect.element(save).not.toBeInTheDocument();
    expect(requests.every((r) => r.path.endsWith("/benchmark-preview"))).toBe(
        true,
    );
});

it("checks only the selected AWS names on demand and discards blocked or mismatched reports on change", async () => {
    const { h, preview, requests } = await previewFlow(true);
    const paths: string[] = [];
    const base = h.route;
    h.route = async (path, options) => {
        if (!path.endsWith("/readiness")) return base(path, options);
        paths.push(path);
        const name = path.split("/").at(-2);
        return h.response(200, {
            model_requests_made: 0,
            model: "fixture",
            endpoint: paths.length > 2 ? "other" : name,
            ready_for_smoke_test: true,
            identity: { status: "verified" },
            route: { status: "reachable" },
            model_access: {
                status: name === "current" ? "available" : "blocked",
            },
        });
    };
    await preview.click();
    const button = page.getByRole("button", { name: "Check AWS access" });
    await expect.element(button).toBeEnabled();
    expect(paths).toHaveLength(0);
    await button.click();
    const list = page.getByRole("list", { name: "AWS access" });
    await expect
        .element(list)
        .toHaveTextContent("current · fixture · AWS checks passed.");
    await expect
        .element(list)
        .toHaveTextContent("new · fixture · Model access blocked.");
    expect(paths.sort()).toEqual([
        "/v1/inference/endpoints/current/readiness",
        "/v1/inference/endpoints/new/readiness",
    ]);
    for (const call of h.calls.filter((c) => paths.includes(c.path))) {
        expect(call.options.method).toBe("POST");
        expect(call.options.body ?? null).toBeNull();
    }
    await button.click();
    await expect.element(list).toHaveTextContent("Access unverified.");
    await expect.element(list).not.toHaveTextContent("checks passed");
    await page
        .getByRole("combobox", { name: "Current model" })
        .selectOptions("new");
    await expect.element(list).not.toBeInTheDocument();
    expect(requests).toHaveLength(1);
});

it("matches saved results by run, separates pacing and switches request-cost basis without another call", async () => {
    const baseline = {
        ...run.rows[0],
        model: "Reference",
        planned_cases: 4,
        completed_cases: 4,
        passed: 3,
        pass_rate: 0.75,
        p50_ms: 100,
        p95_ms: 200,
        warmup_trials: 1,
        recorded_usd: "0.015",
        usd_per_correct: "0.005",
        warmup_usd: "0.003",
        measured_usd: "0.012",
        measured_usd_per_correct: "0.004",
    };
    const next = {
        ...baseline,
        model: "Adapted",
        endpoint: "shared",
        passed: 4,
        pass_rate: 1,
        p50_ms: 50,
        p95_ms: 100,
        recorded_usd: "0.024",
        usd_per_correct: "0.006",
        warmup_usd: "0.016",
        measured_usd: "0.008",
        measured_usd_per_correct: "0.002",
    };
    const group = { ...run, split_size: 4, unique_tasks: 4 };
    const h = await show({
        scores: [
            { ...group, rows: [baseline, next] },
            {
                ...group,
                id: "run-two",
                rows: [{ ...next, revision: "v2", requests_per_minute: 8 }],
            },
            { ...group, id: "skip", rows: [{ ...next, complete: false }] },
        ],
    });
    let reversed = false;
    const calls: string[] = [];
    const original = h.route;
    h.route = async (path, ...args) => {
        const prefix =
            "/v1/environments/datasets/" + datasetId + "/benchmarks/";
        if (!path.startsWith(prefix)) return original!(path, ...args);
        calls.push(path.slice(prefix.length));
        const common = {
            dataset_id: datasetId,
            comparison_group: "abc",
            model_requests_made: 0,
            run_id: "run-one",
            baseline: "endpoint-1",
            unique_tasks: 4,
            trials: 4,
            warmup_trials_per_model: 1,
            baseline_requests_per_minute: null,
            cost_scope: "recorded_model_charges",
            includes_full_operating_cost: false,
            provider_verified: false,
        };
        const rows = ["run-one", "run-two"].map((candidate_run_id, i) => ({
            candidate_run_id,
            candidate: "shared",
            candidate_requests_per_minute: i ? 8 : null,
            counts: { regressed: 0, fixed: 1, both_missed: 0, both_passed: 3 },
            metrics: {
                pass_rate: { baseline: 0.75, candidate: 1, delta: 0.25 },
                p50_ms: { baseline: 100, candidate: 50, delta: -50 },
                p95_ms: { baseline: 200, candidate: 100, delta: -100 },
                tokens: { baseline: null, candidate: null, delta: null },
                recorded_usd: {
                    baseline: "0.015",
                    candidate: "0.024",
                    delta: "0.009",
                },
                usd_per_correct: {
                    baseline: "0.005",
                    candidate: "0.006",
                    delta: "0.001",
                },
                warmup_usd: {
                    baseline: "0.003",
                    candidate: "0.016",
                    delta: "0.013",
                },
                measured_usd: {
                    baseline: "0.012",
                    candidate: "0.008",
                    delta: "-0.004",
                },
                measured_usd_per_correct: {
                    baseline: "0.004",
                    candidate: "0.002",
                    delta: "-0.002",
                },
            },
        }));
        if (path.includes("/changes?"))
            return h.response(200, {
                ...common,
                ...rows[1],
                items: [
                    {
                        category: "fixed",
                        task_id: "repaired",
                        repetition: 1,
                        before: "incorrect",
                        after: "passed",
                    },
                ],
            });
        return h.response(200, {
            ...common,
            rows: reversed ? rows.reverse() : rows,
        });
    };
    await page.getByText("Compare task outcomes").click();
    const button = page.getByRole("button", {
        name: "Compare all to baseline",
    });
    await button.click();
    const summary = page.getByRole("region", { name: "Changes from baseline" });
    await expect.element(summary).toHaveTextContent("+25 pp");
    await expect.element(summary).toHaveTextContent("+$0.001");
    await expect.element(summary).toHaveTextContent("Different request limits");
    await expect
        .element(summary)
        .not.toHaveTextContent("Improved on all three");
    await page
        .getByRole("combobox", { name: "Request costs" })
        .selectOptions("measured");
    await expect.element(summary).toHaveTextContent("−$0.002");
    expect(summary.getByText(/Improved on all three/).elements()).toHaveLength(
        1,
    );
    expect(calls).toEqual([
        "baseline?run_id=run-one&baseline=endpoint-1&candidate_run_id=run-one&candidate=shared&candidate_run_id=run-two&candidate=shared",
    ]);
    await summary.getByRole("button", { name: /Inspect .*v2/ }).click();
    await expect
        .element(page.getByRole("region", { name: "Task changes" }))
        .toHaveTextContent("1 fixed");
    expect(calls[1]).toBe(
        "changes?run_id=run-one&baseline=endpoint-1&candidate_run_id=run-two&candidate=shared",
    );
    reversed = true;
    await button.click();
    await expect
        .element(page.getByText(/Couldn’t match the saved tasks/))
        .toBeVisible();
    await expect.element(summary).not.toBeInTheDocument();
    await expect
        .element(page.getByRole("region", { name: "Task changes" }))
        .not.toBeInTheDocument();
});

it("returns to the inspected baseline page and rereads its prices", async () => {
    const model = run.rows[0];
    const h = await show({
        scores: Array.from({ length: 7 }, (_, n) => ({
            ...run,
            id: "run-" + n,
            rows: [model, { ...model, endpoint: "alternate" }],
        })),
    });
    const calls: string[][] = [];
    const original = h.route;
    h.route = async (path, ...args) => {
        const prefix =
            "/v1/environments/datasets/" + datasetId + "/benchmarks/";
        if (!path.startsWith(prefix)) return original!(path, ...args);
        const query = new URLSearchParams(path.split("?")[1]);
        const endpoints = query.getAll("candidate");
        const runs = query.getAll("candidate_run_id");
        calls.push(runs);
        const common = {
            run_id: "run-0",
            baseline: model.endpoint,
            dataset_id: datasetId,
            comparison_group: "abc",
            model_requests_made: 0,
            unique_tasks: 37,
            trials: 37,
            baseline_requests_per_minute: null,
            warmup_trials_per_model: 0,
            cost_scope: "recorded_model_charges",
            includes_full_operating_cost: false,
            provider_verified: false,
        };
        const equal = (v: number | string) => ({
            baseline: v,
            candidate: v,
            delta: typeof v === "string" ? "0" : 0,
        });
        const rows = runs.map((candidate_run_id, i) => ({
            candidate_run_id,
            candidate: endpoints[i],
            candidate_requests_per_minute: null,
            counts: { both_passed: 36, both_missed: 1, fixed: 0, regressed: 0 },
            metrics: {
                pass_rate: equal(model.pass_rate),
                tokens: equal(model.tokens),
                p50_ms: equal(model.p50_ms),
                p95_ms: equal(model.p95_ms),
                recorded_usd: equal(model.recorded_usd),
                usd_per_correct: equal(model.usd_per_correct),
            },
        }));
        return h.response(
            200,
            path.includes("/changes?")
                ? {
                      ...common,
                      ...rows[0],
                      items: [
                          {
                              task_id: "missing",
                              repetition: 1,
                              category: "both_missed",
                              before: "incorrect",
                              after: "incorrect",
                          },
                      ],
                  }
                : { ...common, rows },
        );
    };
    await page.getByText("Compare task outcomes").click();
    const btn = (name: string) =>
        page.getByRole("button", { name, exact: true });
    await btn("Compare to baseline").click();
    const summary = page.getByRole("region", { name: "Changes from baseline" });
    await summary.getByRole("button", { name: "Next" }).click();
    await expect.element(summary).toHaveTextContent("13 of 13 results");
    await summary.getByRole("button", { name: /Inspect / }).click();
    await expect
        .element(page.getByRole("region", { name: "Task changes" }))
        .toBeVisible();
    await btn("Back to comparison").click();
    await expect.element(summary).toHaveTextContent("13 of 13 results");
    expect(calls.slice(1)).toEqual([["run-6"], ["run-6"], ["run-6"]]);
    await btn("Swap models").click();
    await expect.element(btn("Compare to baseline")).toBeVisible();
});
