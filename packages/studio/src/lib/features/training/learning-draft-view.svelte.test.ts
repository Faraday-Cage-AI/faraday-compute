import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import type { DraftReadiness, DraftRecord } from "./drafts.ts";
import LearningDraftView from "./learning-draft-view.svelte";
import { openLearningDraft } from "./open.ts";
import { draftId, readyFor, savedDraft } from "./testing/draft-fixtures.ts";
import { managedRun, runId } from "./testing/fixtures.ts";

const mocks = vi.hoisted(() => ({
    openManagedRunForm: vi.fn(() => true),
    openNewPlan: vi.fn(async () => {}),
}));

vi.mock("./run-form.ts", () => ({
    openManagedRunForm: mocks.openManagedRunForm,
}));

vi.mock("#lib/features/plans/new-plan.ts", () => ({
    openNewPlan: mocks.openNewPlan,
}));

beforeEach(() => {
    mocks.openManagedRunForm.mockClear();
    mocks.openNewPlan.mockClear();
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const draftPath = `/v1/training-drafts/${draftId}`;
const readinessPath = `/v1/managed-runs/drafts/${draftId}`;

interface Setup {
    draft?: DraftRecord;
    readiness?: () => DraftReadiness | Promise<DraftReadiness>;
    cluster?: boolean;
    trialDigest?: string;
}

async function show({
    draft = savedDraft(),
    readiness = () => readyFor(draft),
    cluster = true,
    trialDigest,
}: Setup = {}) {
    const h = connectHarness(createHarness(), { cluster_configured: cluster });
    h.route = async (url) => {
        if (url === draftPath) return h.response(200, draft);
        if (trialDigest && url.startsWith("/v1/improvements?draft_id="))
            return h.response(200, {
                items: [
                    {
                        draft_digest: trialDigest,
                        step_limit: 100,
                        trial_limit: 3,
                        latest_run_id: null,
                    },
                ],
            });
        if (url === readinessPath) return h.response(200, await readiness());
        if (url === `${draftPath}/events`)
            return h.response(200, [
                {
                    at: "2026-12-09T01:00:00Z",
                    action: "created",
                    actor: "ada@example.test",
                    detail: { revision: 1 },
                },
                {
                    at: "2026-12-09T02:00:00Z",
                    action: "run_started",
                    actor: "ada@example.test",
                    detail: { run_id: runId },
                },
            ]);
        if (url === "/v1/managed-runs/catalog")
            return h.response(200, { models: [], available: false });
        return h.normal(url);
    };
    openLearningDraft(h.studio, { id: draftId });
    const context = studioContext(h.studio);
    const screen = await render(LearningDraftView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    return { h, screen, context };
}

const start = () => page.getByRole("button", { name: "Start training run" });

function linkedRun(digest: string) {
    return {
        ...managedRun(),
        learning_draft: { id: draftId, digest, revision: 1, name: "x" },
    };
}

it("test_draft_history_has_linked_runs_and_never_enables_stale_or_blocked_review", async () => {
    const d = savedDraft();
    let answer = readyFor(d, { items: [linkedRun("old")] });
    const { h, screen } = await show({ draft: d, readiness: () => answer });
    await expect.element(start()).toBeEnabled();
    await expect
        .element(
            page.getByRole("button", { name: `Open run ${"a".repeat(10)}` }),
        )
        .toBeVisible();
    await expect.element(page.getByText("1 · Earlier choices")).toBeVisible();
    expect(h.studio.detail?.title).toBe("support-learning");

    h.studio.managed.pending = {
        id: "pending",
        body: "{}",
        path: "/",
        epoch: 1,
    };
    await expect.element(start()).toBeDisabled();
    h.studio.managed.pending = null;
    await expect.element(start()).toBeEnabled();

    await start().click();
    expect(mocks.openManagedRunForm).toHaveBeenCalledWith(h.studio, {
        draft: d,
    });

    await page.getByRole("button", { name: "Revision history" }).click();
    await expect.element(page.getByText("Revision 1")).toBeVisible();
    await page.getByRole("button", { name: "Open run", exact: true }).click();
    expect(h.studio.detail).toMatchObject({
        key: `managed-run:${runId}`,
        view: "managed-run",
    });
    await screen.unmount();

    for (const [changed, text] of [
        [
            { digest: "old" },
            "This draft changed. Reopen it to review the latest choices.",
        ],
        [{ ready: false, blockers: ["<script>unsafe"] }, "<script>unsafe"],
    ] as [Partial<DraftReadiness>, string][]) {
        answer = readyFor(d, changed);
        const shown = await show({ draft: d, readiness: () => answer });
        await expect.element(page.getByText(text)).toBeVisible();
        await expect.element(start()).toBeDisabled();
        expect(shown.screen.container.querySelector("script")).toBe(null);
        await shown.screen.unmount();
    }
    expect(h.calls.some((c) => c.options.method)).toBe(false);
});

it("test_draft_availability_can_fail_without_hiding_saved_choices_and_stale_loads_are_ignored", async () => {
    const d = savedDraft({
        source: null,
        spec: { ...savedDraft().spec, source: null },
        missing: ["Choose reviewed data"],
        ready_for_setup: false,
    });
    const { h, screen, context } = await show({
        draft: d,
        readiness: () => {
            throw new Error("offline");
        },
    });
    await expect
        .element(page.getByText("Could not load training availability."))
        .toBeVisible();
    await expect.element(page.getByText("42", { exact: true })).toBeVisible();
    await expect.element(page.getByText("tiny", { exact: true })).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Edit choices" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Retry" }))
        .toBeVisible();
    await expect.element(start()).not.toBeInTheDocument();
    await screen.unmount();

    for (const change of [
        (harness: Harness) => harness.studio.epoch++,
        (harness: Harness) =>
            openLearningDraft(harness.studio, { id: "another-draft" }),
    ]) {
        const gate = deferred<Response>();
        h.route = async (url) =>
            url === draftPath || url === readinessPath
                ? gate.wait()
                : h.normal(url);
        connectHarness(h);
        openLearningDraft(h.studio, { id: draftId });
        const late = await render(LearningDraftView, {
            props: { detail: h.studio.detail as Detail },
            context,
        });
        await vi.waitFor(() => expect(gate.requested).toBe(true));
        change(h);
        h.studio.selected = null;
        gate.resolve(h.response(200, d));
        await new Promise((r) => setTimeout(r, 0));
        expect(h.studio.selected).toBe(null);
        expect(late.container.textContent).not.toContain("Training steps");
        await late.unmount();
    }
});

it("edits the latest saved choices as a new revision", async () => {
    const { context } = await show();
    await render(FormHost, { context });
    await page.getByRole("button", { name: "Edit choices" }).click();
    const form = page.getByRole("dialog", { name: "Edit learning draft" });
    await expect
        .element(form.getByRole("textbox", { name: "Draft name" }))
        .toHaveValue("support-learning");
    await expect
        .element(form.getByRole("combobox", { name: "Base model" }))
        .toHaveValue("tiny");
});

it("connects compute only for a ready draft and a configured cluster", async () => {
    const d = savedDraft();
    const { screen } = await show({ draft: d, cluster: false });
    await page.getByRole("button", { name: "Advanced job plan" }).click();
    await page.getByRole("button", { name: "Connect compute" }).click();
    await expect
        .element(page.getByText(/No training cluster is configured/))
        .toBeVisible();
    expect(mocks.openNewPlan).not.toHaveBeenCalled();
    await screen.unmount();

    const { h, screen: ready } = await show({ draft: d });
    await page.getByRole("button", { name: "Advanced job plan" }).click();
    await page.getByRole("button", { name: "Connect compute" }).click();
    await vi.waitFor(() =>
        expect(mocks.openNewPlan).toHaveBeenCalledWith(h.studio, {
            kind: "training",
            method: "sft",
            datasetId: "da7a5e70001",
            learningDraft: d,
        }),
    );
    await ready.unmount();

    await show({
        draft: savedDraft({
            ready_for_setup: false,
            missing: ["Choose a base model and revision"],
        }),
    });
    await page.getByRole("button", { name: "Advanced job plan" }).click();
    await expect
        .element(page.getByRole("button", { name: "Connect compute" }))
        .toBeDisabled();
    await expect
        .element(page.getByText("Choose a base model and revision"))
        .toBeVisible();
});

it("downloads the saved choices and reviews an existing job plan", async () => {
    const { h } = await show({ draft: savedDraft({ plan_id: "p1a2b3c4d5" }) });
    await page.getByRole("button", { name: "Download choices" }).click();
    expect(h.downloads.map((d) => d.filename)).toEqual([
        "support-learning.json",
    ]);
    expect(JSON.parse(await h.downloads[0].blob.text())).toEqual(
        savedDraft().spec,
    );
    await page.getByRole("button", { name: "Advanced job plan" }).click();
    await page.getByRole("button", { name: "Review job plan" }).click();
    expect(h.studio.detail).toMatchObject({ key: "plan:p1a2b3c4d5" });
});

const evaluate = () =>
    page.getByRole("button", { name: "Evaluate and compare" });
const compare = () =>
    page.getByRole("button", { name: "Compare models", exact: true });
const check = () => page.getByRole("button", { name: "Check evals" });
const results = () => page.getByRole("region", { name: "Model results" });

async function datasetDraft() {
    const { h, screen } = await show();
    await expect.element(evaluate()).toBeVisible();
    const id = savedDraft().source!.id;
    const path = "/v1/data/artifacts/datasets/" + id;
    const history =
        "/v1/environments/datasets/" + id + "/benchmarks?offset=0&limit=10";
    const approved = {
        id,
        kind: "datasets",
        sources: [{ id: "snapshot" }],
        files: { "train.sft.jsonl": "5".repeat(64) },
        source_eligibility: { usable: true, state: "independent" },
    };
    const original = h.route;
    let version: unknown = approved;
    h.route = (url, options) => {
        if (url === path) return h.response(200, version);
        if (url === history)
            return h.response(200, {
                dataset_id: id,
                items: [],
                next_offset: null,
                model_requests_made: 0,
            });
        return original(url, options);
    };
    expect(h.calls.some((c) => c.path === path || c.path === history)).toBe(
        false,
    );
    return {
        h,
        screen,
        approved,
        change: (next: unknown) => {
            version = next;
        },
        reads: () => h.calls.filter((c) => c.path === history),
        writes: () => h.calls.filter((c) => c.options.method === "POST"),
    };
}

it("only reads the saved version for viewers and unsupported sources", async () => {
    const { h, reads, writes, change, approved } = await datasetDraft();
    h.studio.workspace!.workspace_role = "viewer";
    await evaluate().click();
    await expect
        .element(results())
        .toHaveTextContent("No benchmark runs saved");
    expect(reads()).toHaveLength(1);
    await expect.element(check()).not.toBeInTheDocument();
    await expect.element(compare()).not.toBeInTheDocument();
    await evaluate().click();
    await expect.element(results()).not.toBeInTheDocument();
    h.studio.workspace!.workspace_role = "operator";
    change({ ...approved, counts: { train: 999, dev: 1, test: 1 } });
    await evaluate().click();
    await expect.element(page.getByText(/up to 1,000 examples/)).toBeVisible();
    await expect.element(compare()).not.toBeInTheDocument();
    expect(writes()).toEqual([]);
});

it("withholds results when a draft file or its source status cannot be verified", async () => {
    const { reads, change, approved } = await datasetDraft();
    for (const version of [
        { ...approved, files: { "train.sft.jsonl": "4".repeat(64) } },
        { ...approved, source_eligibility: null },
        { ...approved, id: "another-dataset" },
    ]) {
        change(version);
        await evaluate().click();
        await expect.element(page.getByText(/Reopen it to/)).toBeVisible();
        await expect.element(results()).not.toBeInTheDocument();
        await expect.element(compare()).not.toBeInTheDocument();
        await evaluate().click();
        await expect
            .element(page.getByText(/Reopen it to/))
            .not.toBeInTheDocument();
    }
    expect(reads()).toEqual([]);
});

it("withdraws results if access changes before checking the grader", async () => {
    const { change, approved, writes } = await datasetDraft();
    await evaluate().click();
    await expect
        .element(results())
        .toHaveTextContent("No benchmark runs saved");
    change({
        ...approved,
        source_eligibility: { usable: false, state: "withdrawn" },
    });
    await check().click();
    await expect
        .element(page.getByText("Source permission needs attention"))
        .toBeVisible();
    await expect.element(results()).not.toBeInTheDocument();
    expect(writes()).toEqual([]);
});

it("refuses to prepare a comparison for a superseded draft", async () => {
    const { h, writes } = await datasetDraft();
    await evaluate().click();
    await expect
        .element(results())
        .toHaveTextContent("No benchmark runs saved");
    const route = h.route;
    h.route = (url, opts) =>
        url === draftPath
            ? h.response(
                  200,
                  savedDraft({ digest: "e".repeat(64), revision: 3 }),
              )
            : route(url, opts);
    await compare().click();
    await expect.element(page.getByText(/This draft changed/)).toBeVisible();
    await expect.element(results()).not.toBeInTheDocument();
    expect(writes()).toEqual([]);
});

it("ignores a late approval in a different workspace", async () => {
    const { h, writes } = await datasetDraft();
    await evaluate().click();
    await expect
        .element(results())
        .toHaveTextContent("No benchmark runs saved");
    const gate = deferred<Response>();
    const route = h.route;
    h.route = (url, opts) =>
        url === draftPath ? gate.wait() : route(url, opts);
    await compare().click();
    await vi.waitFor(() => expect(gate.requested).toBe(true));
    h.studio.epoch++;
    gate.resolve(h.response(200, savedDraft()));
    await expect.element(results()).not.toBeInTheDocument();
    expect(writes()).toEqual([]);
});

it("compares models on the draft's workflow before training", async () => {
    const workflow = savedDraft({
        source: {
            ...savedDraft().source,
            id: "env-a",
            kind: "environments",
            name: "Refunds",
        } as DraftRecord["source"],
    });
    const { h, screen } = await show({ draft: workflow });
    await expect
        .element(page.getByText("Refunds", { exact: true }))
        .toBeVisible();
    await expect.element(evaluate()).not.toBeInTheDocument();
    await page.getByRole("button", { name: "Compare models first" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "comparison-choice",
        params: { kind: "endpoints" },
    });
    await screen.unmount();

    const { h: ready, screen: shown } = await show({ draft: workflow });
    ready.studio.endpoints = [
        {
            config: {
                name: "baseline",
                model: "local",
                base_url: "http://localhost",
                data_policy_ref: "synthetic",
            },
        },
    ];
    await page.getByRole("button", { name: "Compare models first" }).click();
    expect(ready.studio.form?.title).toBe("Benchmark models");
    expect(ready.calls.some((c) => c.options.method)).toBe(false);
    await expect
        .element(page.getByRole("button", { name: "Back to workflow" }))
        .toBeVisible();
    await shown.unmount();

    await show();
    await expect.element(page.getByText("Saved draft")).toBeVisible();
    expect(
        page.getByRole("button", { name: "Compare models first" }).query(),
    ).toBeNull();
});

it("separates available local trials from disabled managed training", async () => {
    const d = savedDraft();
    await show({
        draft: d,
        cluster: false,
        trialDigest: d.digest,
        readiness: () =>
            readyFor(d, { ready: false, blockers: ["No managed worker yet"] }),
    });
    await expect
        .element(page.getByText("Local worker", { exact: true }))
        .toBeVisible();
    await expect.element(start()).not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Edit choices" }))
        .toBeVisible();
    await expect
        .element(page.getByText("No managed worker yet"))
        .not.toBeVisible();
    await page
        .getByRole("button", { name: "Managed training requirements" })
        .click();
    await expect.element(page.getByText("No managed worker yet")).toBeVisible();
});

it("keeps the managed run path open for a mismatched trial revision", async () => {
    const d = savedDraft();
    await show({ draft: d, trialDigest: "a".repeat(64) });
    await expect.element(start()).toBeEnabled();
    await expect
        .element(page.getByText("Local worker", { exact: true }))
        .not.toBeInTheDocument();
});
