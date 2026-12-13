import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { schemas } from "#lib/features/plans/testing/fixtures.ts";
import { openNewLearningDraft } from "#lib/features/training/open.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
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

vi.mock("#lib/features/training/open.ts", () => ({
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

interface Options {
    kind?: "datasets" | "snapshots";
    manifest?: ArtifactManifest;
    files?: Record<string, string>;
}

async function show({
    kind = "datasets",
    manifest = datasetManifest(),
    files = {},
}: Options = {}) {
    const h = connectHarness(createHarness(), {
        artifacts: [snapshot(), dataset()],
    });
    h.studio.schemas = schemas();
    const id = manifest.id;
    const base = `/v1/data/artifacts/${kind}/${id}`;
    h.route = async (url) => {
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
