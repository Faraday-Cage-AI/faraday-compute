import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    companySession,
    connectHarness,
    createHarness,
} from "#lib/test/studio-harness.ts";
import {
    savedExamples,
    gpuRates,
    budgetReview,
    retryReview,
    sagemakerCatalog,
    managedRun,
    servableRun,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import type { ManagedWorkflow } from "#lib/features/training/types.ts";
import UploadTrainer from "./upload-trainer.svelte";
import { practiceOrders } from "./upload.ts";
import { thresholdRecipe, type PracticeSet } from "./synthetic.ts";
import { endpoint } from "../environments/comparisons/testing/fixtures.ts";

afterEach(() => vi.unstubAllGlobals());

function show(
    synthetic = false,
    compact = false,
    stale = false,
    wrongRecipe = false,
    rawOrderMinimum?: number | null,
    plan?: ManagedWorkflow,
    practiceSet?: PracticeSet,
    forDraft: boolean | "dpo" | "reward" = false,
) {
    const h = connectHarness(createHarness());
    const close = vi.fn();
    const catalog = sagemakerCatalog({
        compute: { profile_sha256: "c".repeat(64) },
        compute_rate: {
            hourly_usd: "1.50",
            instance_types: ["ml.g6.xlarge", "ml.g5.xlarge"],
        },
        project: "orders",
        synthetic_only: synthetic,
        save_after_evaluation: true,
        short_answers: compact,
        training_options: [
            {
                method: "sft",
                models: compact ? ["qwen", "qwen3-06b"] : ["qwen"],
            },
            { method: "dpo", models: ["preference"] },
            { method: "reward", models: ["reward-base", "other-scorer"] },
        ],
    });
    h.studio.managed.catalog = catalog;
    vi.spyOn(h.studio, "refresh").mockResolvedValue(undefined);
    const detail = vi
        .spyOn(h.studio, "openDetail")
        .mockImplementation(() => {});
    const dataset = {
        ...savedExamples(),
        follow_ups_available: true,
        id: "d".repeat(64),
        project: "orders",
        kind: "datasets",
        evidence_kind: synthetic ? "synthetic" : "customer",
        name: "company-examples",
        counts: practiceSet?.data.wording_test?.counts ?? {
            train: 37,
            dev: 10,
            test: 12,
        },
    };
    let activeDataset = dataset;
    let first = true;
    h.route = async (url, options) => {
        if (
            url === "/v1/data/datasets/" + activeDataset.id + "/eval-check" ||
            url === "/v1/data/datasets/" + activeDataset.id + "/benchmark-plan"
        ) {
            const id = stale ? "9".repeat(64) : activeDataset.id;
            const keep = url.endsWith("/benchmark-plan");
            const benchmark = keep
                ? JSON.parse(String(options.body)).benchmark
                : null;
            stale = false;
            return h.response(200, {
                ...(keep ? { environment_id: "a".repeat(64) } : {}),
                ...(benchmark
                    ? {
                          plan: {
                              spec: benchmark,
                              environment_id: "a".repeat(64),
                              unique_tasks_per_model: 5,
                              maximum_model_requests: benchmark.prompt_search
                                  ? 15
                                  : 5 * benchmark.models.length,
                              approval_digest: "b".repeat(64),
                          },
                      }
                    : {}),
                dataset_id: id,
                counts: activeDataset.counts,
                group_counts: activeDataset.counts,
                metric: "exact_match",
                evidence_kind: activeDataset.evidence_kind,
                dev_sha256: "e".repeat(64),
                split: "dev",
                practice: false,
                model_requests: 0,
                engine: "harbor",
                harbor: { version: "0.28.0", checked: 3 },
                controls: {
                    checked: 10,
                    correct_accepted: 10,
                    wrong_rejected: 10,
                    constant_hits: 7,
                    distinct_train_answers: 2,
                    distinct_dev_answers: 2,
                    new_wording: 0,
                },
            });
        }
        if (url === "/v1/data/reviewed-uploads")
            return h.response(201, { dataset });
        if (url === "/v1/data/eval-suites") {
            const result = await h.route(
                "/v1/data/datasets/" + dataset.id + "/eval-check",
                options,
            );
            return h.response(201, {
                dataset,
                evaluation: {
                    ...(await result.json()),
                    environment_id: "a".repeat(64),
                },
            });
        }
        if (
            url ===
            "/v1/data/datasets/" + dataset.id + "/training-variants/preview"
        ) {
            const { recipe: requested } = JSON.parse(String(options.body));
            const recipe =
                requested === "auto" || requested === "gaps"
                    ? "format-v1"
                    : requested;
            return h.response(200, {
                dataset: dataset.id,
                ...(requested === "gaps" ? { focus: "rare_answer" } : {}),
                recipe,
                training_rows: 37,
                max_additions: 941,
                variants: [
                    {
                        id: "e".repeat(64),
                        source_row: 2,
                        ...(recipe === "reservation-v1"
                            ? {
                                  original:
                                      "Stock 110 | QA A | Reserved 10 | Order 100",
                                  original_answer: "ship",
                                  prompt: "Stock 110 | QA A | Reserved 11 | Order 100",
                              }
                            : {
                                  original: "Order 1 has an active hold.",
                                  original_answer: "hold",
                                  prompt: '{"request":"Order 1 has an active hold."}',
                              }),
                        answer: "hold",
                    },
                ],
            });
        }
        if (url === "/v1/data/datasets/" + dataset.id + "/follow-ups/preview") {
            const { change = "Could you check again?" } = JSON.parse(
                String(options.body),
            );
            return h.response(200, {
                dataset: dataset.id,
                evidence_kind: dataset.evidence_kind,
                model_requests: 0,
                preview_digest: "7".repeat(64),
                training_rows: dataset.counts.train,
                holdout_sha256: {
                    dev: dataset.files["dev.eval.jsonl"],
                    test: dataset.files["test.eval.jsonl"],
                },
                cases: [
                    {
                        id: "8".repeat(64),
                        source_row: 2,
                        original: "When can I collect?",
                        change,
                        prompt: "When can I collect?\n\nFollow-up\n" + change,
                    },
                ],
            });
        }
        if (
            url === "/v1/data/datasets/" + dataset.id + "/training-variants" ||
            url === "/v1/data/datasets/" + dataset.id + "/follow-ups"
        ) {
            const child = {
                ...dataset,
                id: "f".repeat(64),
                counts: { ...dataset.counts, train: 38 },
                training_variants: {
                    source_dataset: dataset.id,
                    recipe: url.endsWith("/follow-ups")
                        ? "follow-up-v1"
                        : JSON.parse(String(options.body)).recipe,
                    added: 1,
                },
            };
            activeDataset = child;
            return h.response(201, { dataset: child });
        }
        if (url === "/v1/environments/from-dataset")
            return h.response(201, {
                id: "b".repeat(64),
                dataset_id: dataset.id,
                name: dataset.name,
                files: { "dev.tasks.jsonl": "e".repeat(64) },
            });
        if (
            url ===
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true"
        ) {
            const {
                id,
                model,
                instance_type,
                method,
                short_answers,
                order_balance,
                full_test_split,
                stage_limit_seconds = 900,
                batch_size = 1,
                max_steps,
                lora_rank,
                gradient_accumulation_steps = 2,
                serving_requests = 32,
            } = JSON.parse(String(options.body));
            const resolved =
                method === "auto"
                    ? model === "reward-base"
                        ? "reward"
                        : model === "preference"
                          ? "dpo"
                          : "sft"
                    : method;
            const firstQuote = first;
            const blocked = plan && first;
            first = false;
            return h.response(200, {
                profile_sha256: "c".repeat(64),
                customer_compute: h.studio.managed.catalog?.customer_compute
                    ? { ...h.studio.managed.catalog.customer_compute }
                    : undefined,
                ...(plan
                    ? {
                          workflow: plan,
                          next_action: blocked
                              ? "recheck_capacity"
                              : "approve_training_and_serving",
                      }
                    : {}),
                ...(blocked
                    ? {
                          launch_blocked: {
                              reason: "compute",
                              available_usd: "0.41",
                              required_usd: "2.37",
                          },
                      }
                    : {}),
                recommendation: { method: resolved, adapter: "lora" },
                ...(rawOrderMinimum !== undefined
                    ? { raw_order_review: { min_score: rawOrderMinimum } }
                    : {}),
                request: {
                    id,
                    model,
                    instance_type,
                    source: { kind: "datasets", id: activeDataset.id },
                    recipe: {
                        method: resolved,
                        ...(order_balance ? { order_balance: "v1" } : {}),
                        max_steps: max_steps ?? (short_answers ? 64 : 210),
                        batch_size: wrongRecipe ? 1 : batch_size,
                        lora_rank,
                        gradient_accumulation_steps,
                        max_length: short_answers ? 512 : 2048,
                    },
                    evaluation: {
                        min_score: short_answers ? 1 : 0.9,
                        max_tokens: short_answers ? 32 : 256,
                        metric: "exact_match",
                        max_samples:
                            full_test_split && !firstQuote
                                ? activeDataset.counts.test
                                : 100,
                    },
                    training_timeout_seconds: stage_limit_seconds,
                    serving_seconds: stage_limit_seconds,
                    serving_requests,
                },
                reserved: false,
                data_origin: dataset.evidence_kind,
                compute_hold_usd: "2.37",
                inference_hold_usd: (serving_requests * 0.01).toFixed(2),
                idle_seconds: 300,
            });
        }
        if (url === "/v1/managed-runs" && options.method === "POST")
            return h.response(201, {
                ...managedRun("queued"),
                id: JSON.parse(String(options.body)).id.replaceAll("-", ""),
            });
        return h.normal(url);
    };
    render(UploadTrainer, {
        props: {
            close,
            practiceSet,
            draftTarget: forDraft
                ? {
                      name: "order-routing",
                      method: forDraft === true ? "sft" : forDraft,
                      id: "draft-1",
                      digest: "a".repeat(64),
                  }
                : undefined,
        },
        context: studioContext(h.studio),
    });
    return { h, detail, close };
}
const button = (name: string) =>
    page.getByRole("button", { name, exact: true });
const unfold = (name: string) => page.getByText(name, { exact: true }).click();
const openSettings = () => unfold("Settings");
const openTools = () => unfold("More examples and comparisons");
const pick = () =>
    page
        .getByLabelText(/CSV, TSV/)
        .upload(new File([practiceOrders()], "private-account.csv"));

function connectedCluster(provider: "azure" | "gcp" | "kubernetes") {
    const context = show();
    const { studio } = context.h;
    studio.managed.catalog = {
        ...studio.managed.catalog!,
        execution: "kubernetes",
        customer_uploads: true,
        save_after_evaluation: false,
        customer_compute: {
            owner: "customer",
            provider,
            workspace: "home",
            reference_suffix: "4321",
        },
    };
    return context;
}

function savedCluster(pairs = false, name = "company-examples", setup = false) {
    const { h } = setup ? stagingOrders() : connectedCluster("gcp");
    const row = {
        ...savedExamples(),
        name,
        evidence_kind: setup ? ("synthetic" as const) : ("customer" as const),
    };
    if (pairs) Object.assign(row.files, { "train.dpo.jsonl": "b".repeat(64) });
    h.studio.workspace!.artifacts = [row];
    const policy = {
        tenant: h.studio.workspace!.tenant,
        project: row.project,
        rights_ref: "reviewed",
        allowed_uses: ["training", "evaluation"],
    };
    const manifest = {
        ...row,
        follow_ups_available: false,
        files: { ...row.files },
        spec: { name: row.name, metric: row.metric },
        policy,
        sources: [{ policy }],
        source_eligibility: { usable: true },
    };
    const route = h.route;
    h.route = (url, opts) =>
        url === "/v1/data/artifacts/datasets/" + row.id
            ? Promise.resolve(h.response(200, manifest))
            : route(url, opts);
    const pick = () =>
        page.getByLabelText("Saved dataset").selectOptions(row.id);
    return { h, row, manifest, pick, check: button("Check evals and cost") };
}

function savedVersion(recipe = "format-v1") {
    const saved = savedCluster();
    const { h, row, manifest } = saved;
    const snapshot = "9".repeat(64);
    Object.assign(manifest.sources[0], { id: snapshot });
    Object.assign(manifest.spec, { snapshot_ids: [snapshot] });
    const source = {
        ...structuredClone(manifest),
        id: "a".repeat(64),
        counts: { ...row.counts, train: row.counts.train - 2 },
        files: { ...row.files, "train.sft.jsonl": "8".repeat(64) },
    };
    const revision = { source_dataset: source.id, recipe, added: 2 };
    Reflect.deleteProperty(manifest, "reviewed_upload");
    const child = { ...row, training_variants: revision };
    Reflect.deleteProperty(child, "reviewed_upload");
    const approval = { ...revision, approved_by: "reviewer" };
    Object.assign(manifest, { training_variants: approval });
    // The original may be outside the current page of the inventory.
    h.studio.workspace!.artifacts = [child];
    const route = h.route;
    h.route = (url, opts) =>
        url === "/v1/data/artifacts/datasets/" + source.id
            ? Promise.resolve(h.response(200, source))
            : route(url, opts);
    return { ...saved, source, child, approval };
}

it.each([
    ["format-v1", "2 synthetic examples"],
    ["follow-up-v1", "2 follow-ups"],
])(
    "reopens a saved version with %s and checks only that version",
    async (recipe, label) => {
        const { h, pick, check, row } = savedVersion(recipe);
        await expect
            .element(page.getByRole("option", { name: new RegExp(label) }))
            .toBeInTheDocument();
        await pick();
        await expect
            .element(page.getByText(/Version dddddddd · Original aaaaaaaa/))
            .toBeVisible();
        await check.click();
        await expect
            .element(button("Start training on Google Cloud GKE"))
            .toBeEnabled();
        const calls = writesOf(h.calls);
        expect(calls.map((c) => c.path)).toEqual([
            "/v1/data/datasets/" + row.id + "/eval-check",
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
        ]);
        expect(JSON.parse(String(calls[1].options.body)).dataset).toBe(row.id);
        expect(button("Preview examples").query()).toBeNull();
    },
);

it.each([
    "withdrawal",
    "snapshot",
    "training",
    "dev",
    "test",
    "approval",
    "recipe",
    "count",
    "rights",
    "rights reference",
    "project",
    "review",
])("blocks saved additions after a change to %s", async (change) => {
    const { h, source, pick, check, approval } = savedVersion();
    if (change === "withdrawal") source.source_eligibility.usable = false;
    if (change === "snapshot")
        Object.assign(source.sources[0], { id: "6".repeat(64) });
    if (change === "training") source.files["train.sft.jsonl"] = "1".repeat(64);
    if (change === "dev") source.files["dev.eval.jsonl"] = "6".repeat(64);
    if (change === "test") source.files["test.eval.jsonl"] = "6".repeat(64);
    if (change === "approval") approval.approved_by = " ";
    if (change === "recipe") approval.recipe = "follow-up-v1";
    if (change === "count") source.counts.train--;
    if (change === "rights")
        source.sources[0].policy.allowed_uses = ["evaluation"];
    if (change === "rights reference")
        source.sources[0].policy.rights_ref = "other";
    if (change === "project") source.policy.project = "other";
    if (change === "review") source.reviewed_upload = false;
    await pick();
    await check.click();
    await expect
        .element(page.getByText(/Review source permissions|Saved data changed/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps unreviewed versions out of the saved picker", async () => {
    const { h, child, row } = savedVersion("unknown");
    h.studio.workspace!.artifacts = [child, { ...row, id: "f".repeat(64) }];
    await expect.element(page.getByLabelText("Saved dataset")).toBeVisible();
    expect(page.getByRole("option", { name: /dddddddd/ }).query()).toBeNull();
});

it("blocks saved pairs on a reviewed SFT only operator before any checks", async () => {
    const { h, pick, check } = savedCluster(true);
    h.studio.managed.catalog!.reviewed_sft_only = true;
    await pick();
    await expect
        .element(page.getByText(/without preference pairs/))
        .toBeVisible();
    await expect.element(check).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([
    ["customer-support-classification", "customer-support-cla"],
    ["orders--west---", "orders-west"],
    ["order-identifiers-ab-c", "order-identifiers-ab"],
])(
    "uses a valid run label for saved dataset %s without changing its ID",
    async (name, label) => {
        const { h, pick, check, row } = savedCluster(false, name);
        await pick();
        await check.click();
        await expect
            .element(button("Start training on Google Cloud GKE"))
            .toBeEnabled();
        const call = writesOf(h.calls).at(-1);
        expect(JSON.parse(String(call?.options.body))).toMatchObject({
            name: label,
            dataset: row.id,
        });
        expect(row.name).toBe(name);
    },
);

it("opens a scoped MCP prompt for a saved cluster dataset and closes it on profile change", async () => {
    const { h, pick, check, row } = savedCluster();
    await pick();
    expect(button("Use MCP").query()).toBeNull();
    await check.click();
    await button("Use MCP").click();
    const dialog = page.getByRole("dialog", { name: "Faraday MCP" });
    await expect.element(dialog).toBeVisible();
    await dialog.getByText("Full prompt").click();
    const selection = {
        expected_workspace: "home",
        expected_tenant: h.studio.workspace!.tenant,
        dataset_id: row.id,
        expected_profile_sha256: "c".repeat(64),
        expected_dev_sha256: "e".repeat(64),
    };
    await expect
        .element(dialog)
        .toHaveTextContent(JSON.stringify({ goal: "train", ...selection }));
    await dialog.getByLabelText("Task").selectOptions("compare");
    await expect
        .element(dialog)
        .toHaveTextContent(JSON.stringify({ goal: "compare", ...selection }));
    expect(dialog.element().textContent).not.toContain(row.name);
    h.studio.managed.catalog = {
        ...h.studio.managed.catalog!,
        compute: { profile_sha256: "f".repeat(64) },
    };
    await expect.element(dialog).not.toBeInTheDocument();
    await expect.element(button("Use MCP")).not.toBeInTheDocument();
});

it("explains the limit of exact grading before supervised training", async () => {
    const { h, pick, check } = savedCluster();
    await pick();
    await check.click();
    await openSettings();
    await expect
        .element(page.getByText("Exact match can fail a good paraphrase."))
        .toBeVisible();
    await openTools();
    await expect.element(button("Compare replies blind")).toBeEnabled();
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body)),
    ).toMatchObject({ method: "sft" });
});

it("keeps reviewed preferences as pairs for the DPO quote", async () => {
    const { h, pick, check } = savedCluster(true);
    await pick();
    await check.click();
    await openSettings();
    await expect
        .element(page.getByText(/Exact match can fail a good paraphrase/))
        .toBeVisible();
    await expect
        .element(button("Start training on Google Cloud GKE"))
        .toBeEnabled();
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body)),
    ).toMatchObject({
        model: "preference",
        method: "dpo",
    });
});

it("stops before eval if the compute account changes while reading a saved upload", async () => {
    const { h, pick, check } = savedCluster();
    const read = h.route;
    h.route = async (url, opts) => {
        const response = await read(url, opts);
        if (url.includes("/artifacts/datasets/"))
            h.studio.managed.catalog!.customer_compute!.reference_suffix =
                "1234";
        return response;
    };
    await pick();
    await check.click();
    await expect
        .element(page.getByText(/data or connection changed/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps saved training data unavailable for a viewer", async () => {
    const { h, check } = savedCluster();
    await expect.element(check).toBeVisible();
    h.studio.workspace!.workspace_role = "viewer";
    await expect.element(check).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([false, true])(
    "reopens saved setup evals without retaining or quoting (pairs %s)",
    async (pairs) => {
        const { h, row, pick } = savedCluster(pairs, "setup-orders", true);
        await pick();
        await button("Check saved evals").click();
        await expect.element(button("Use MCP")).toBeVisible();
        expect(button("Check evals and cost").query()).toBeNull();
        expect(writesOf(h.calls).map((c) => c.path)).toEqual([
            "/v1/data/datasets/" + row.id + "/eval-check",
        ]);
    },
);

it("keeps company data blocked on a synthetic-only setup", async () => {
    const { h, pick } = savedCluster();
    const catalog = h.studio.managed.catalog!;
    catalog.available = false;
    catalog.customer_setup_only = true;
    catalog.synthetic_only = true;
    await pick();
    await expect
        .element(page.getByText(/does not allow company data/))
        .toBeVisible();
    await expect.element(button("Check saved evals")).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("rechecks the original split and quotes without uploading or submitting a saved dataset", async () => {
    const { h, row, pick, check } = savedCluster();
    await expect.element(check).toBeDisabled();
    await pick();
    await check.click();
    await expect
        .element(button("Start training on Google Cloud GKE"))
        .toBeEnabled();
    const calls = writesOf(h.calls);
    expect(calls.map((c) => c.path)).toEqual([
        "/v1/data/datasets/" + row.id + "/eval-check",
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
    ]);
    expect(JSON.parse(String(calls[1].options.body)).dataset).toBe(row.id);
});

it.each(["permissions", "tenant", "file", "rights"])(
    "blocks changed %s before checking a saved dataset",
    async (cause) => {
        const { h, manifest, pick, check } = savedCluster();
        if (cause === "permissions") manifest.source_eligibility.usable = false;
        if (cause === "tenant") manifest.policy.tenant = "neighbor";
        if (cause === "file") manifest.files["dev.eval.jsonl"] = "0".repeat(64);
        if (cause === "rights") manifest.policy.allowed_uses = ["evaluation"];
        await pick();
        await check.click();
        await expect
            .element(
                page.getByText(/Review source permissions|Saved data changed/),
            )
            .toBeVisible();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it("does not copy saved data to another project or a synthetic-only operator", async () => {
    const { h, pick, check } = savedCluster();
    const catalog = h.studio.managed.catalog!;
    catalog.project = "another";
    await pick();
    await expect
        .element(page.getByText(/belongs to another project/))
        .toBeVisible();
    await expect.element(check).toBeDisabled();
    catalog.project = "orders";
    catalog.customer_uploads = false;
    await pick();
    await expect
        .element(page.getByText(/does not allow company data/))
        .toBeVisible();
    await expect.element(check).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

function stagingOrders() {
    const context = show(true);
    const { h } = context;
    const catalog = h.studio.managed.catalog!;
    catalog.available = false;
    catalog.customer_setup_only = true;
    catalog.customer_uploads = false;
    catalog.customer_compute = {
        owner: "customer",
        workspace: "home",
        provider: "aws",
        reference_suffix: "1234",
    };
    const base = h.route;
    h.route = async (url, options) => {
        if (url !== "/v1/data/record-practice") return base(url, options);
        const recipe = JSON.parse(String(options.body));
        return h.response(200, {
            version: "order-notes-v1",
            recipe,
            evidence_kind: "synthetic",
            count: 60,
            edge_cases: 30,
            model_requests: 0,
            metric: "exact_match",
            labels: { ship: 15, hold: 45 },
            rows: Array.from({ length: 60 }, (_, i) => ({
                row: i + 1,
                group: String(Math.floor(i / 4)).padStart(64, "0"),
                prompt: "Sample order " + i,
                answer: i % 4 ? "hold" : "ship",
                ...(recipe.pairs ? { rejected: i % 4 ? "ship" : "hold" } : {}),
            })),
        });
    };
    return context;
}

it.each([false, true])(
    "previews only public settings and saves approved setup orders (pairs %s)",
    async (pairs) => {
        const { h } = stagingOrders();
        const catalog = h.studio.managed.catalog!;
        if (pairs)
            catalog.training_options = catalog.training_options!.filter(
                (o) => o.method !== "sft",
            );
        await pick();
        const confirm = page.getByRole("checkbox", { name: /I reviewed/ });
        await expect.element(confirm).toBeDisabled();
        await button("Try generated examples").click();
        await expect.element(confirm).toBeEnabled();
        await expect.element(confirm).not.toBeChecked();
        const preview = writesOf(h.calls);
        expect(preview.map((c) => c.path)).toEqual([
            "/v1/data/record-practice",
        ]);
        expect(JSON.parse(String(preview[0].options.body))).toEqual({
            count: 60,
            seed: 42,
            task: "order_release",
            varied_wording: true,
            offset: 0,
            ...(pairs ? { pairs: true } : {}),
        });
        await confirm.click();
        await button("Save and build evals").click();
        await expect
            .element(page.getByText("Evaluation ready", { exact: true }))
            .toBeVisible();
        const writes = writesOf(h.calls);
        expect(writes.map((p) => p.path)).toEqual([
            "/v1/data/record-practice",
            "/v1/data/eval-suites",
        ]);
        expect(
            new Headers(writes[1].options.headers).get(
                "X-Faraday-Profile-SHA256",
            ),
        ).toBe(catalog.compute!.profile_sha256);
        const saved = JSON.parse(String(writes[1].options.body));
        expect(saved).toMatchObject({
            name: "order-notes",
            evidence_kind: "synthetic",
            project: "orders",
            approve_retained_copy: true,
        });
        expect(saved.rows).toHaveLength(60);
        expect(saved.rows[0].rejected).toBe(pairs ? "hold" : undefined);
        expect(String(writes[1].options.body)).not.toContain("private-account");
    },
);

it("requires undoing every manual change before a sample can be used as synthetic again", async () => {
    const { h } = stagingOrders();
    await button("Try a messy sample").click();
    const confirm = page.getByRole("checkbox", {
        name: /sending these synthetic/,
    });
    await confirm.click();
    for (const i of [2, 3]) {
        await button("Edit row " + i).click();
        await page
            .getByRole("textbox", { name: /approved answer/i })
            .fill("manually added");
        await button("Apply and recheck").click();
        await expect
            .element(page.getByText(/Manual edits count/))
            .toBeVisible();
        await expect
            .element(button("Check sample evals"))
            .not.toBeInTheDocument();
        await expect.element(button("Save and build evals")).toBeDisabled();
    }
    await button("Undo edit to row 3").click();
    await expect
        .element(page.getByRole("checkbox", { name: /I reviewed/ }))
        .toBeDisabled();
    await button("Undo edit to row 2").click();
    await expect.element(confirm).toBeEnabled();
    await expect.element(confirm).not.toBeChecked();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps edited generated rows off a synthetic operator until fully undone", async () => {
    const { h } = stagingOrders();
    await button("Try generated examples").click();
    const approval = page.getByRole("checkbox", { name: /I reviewed/ });
    await approval.click();
    await button("Edit row 1").click();
    await page.getByRole("textbox", { name: /^answer$/i }).fill("hand-written");
    await button("Apply and recheck").click();
    await expect.element(approval).not.toBeChecked();
    await expect.element(approval).toBeDisabled();
    await expect
        .element(page.getByLabelText("Approval reference"))
        .toHaveValue("");
    await expect.element(page.getByText(/rows · Company data/)).toBeVisible();
    await button("Undo edit to row 1").click();
    await expect.element(approval).toBeEnabled();
    await expect.element(approval).not.toBeChecked();
    await approval.click();
    await button("Save and build evals").click();
    await expect
        .element(page.getByText("Evaluation ready", { exact: true }))
        .toBeVisible();
    const calls = writesOf(h.calls);
    expect(calls.map((c) => c.path)).toEqual([
        "/v1/data/record-practice",
        "/v1/data/eval-suites",
    ]);
    expect(String(calls[1].options.body)).not.toContain("hand-written");
    await button("Use MCP").click();
    await page.getByText("Full prompt").click();
    await expect
        .element(page.getByRole("dialog", { name: "Faraday MCP" }))
        .toHaveTextContent(
            '"expected_profile_sha256":"' + "c".repeat(64) + '"',
        );
    expect(writesOf(h.calls)).toHaveLength(2);
});

it("discards the setup preview when the operator changes during generation", async () => {
    const { h } = stagingOrders();
    const base = h.route;
    h.route = async (url, options) => {
        const response = await base(url, options);
        if (url === "/v1/data/record-practice")
            h.studio.managed.catalog!.compute!.profile_sha256 = "3".repeat(64);
        return response;
    };
    await button("Try generated examples").click();
    await expect.element(button("Try generated examples")).toBeEnabled();
    await expect
        .element(page.getByLabelText("Dataset name"))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(1);
});

it("requires fresh rights when a sample becomes company data", async () => {
    const { h } = show();
    await button("Try a messy sample").click();
    await button("Edit row 2").click();
    await page
        .getByRole("textbox", { name: /approved answer/i })
        .fill("corrected");
    await button("Apply and recheck").click();
    await expect
        .element(page.getByLabelText("Approval reference"))
        .toHaveValue("");
    await page.getByLabelText("Approval reference").fill("explicitly reviewed");
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByRole("checkbox", { name: /I reviewed/ }).click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const [upload] = writesOf(h.calls);
    expect(JSON.parse(String(upload.options.body))).toMatchObject({
        evidence_kind: "customer",
        approved_by: "Reviewer",
        rights_ref: "explicitly reviewed",
    });
});

it("saves an approved eval suite in the bound project during setup without preparing a run", async () => {
    const { h } = show();
    const catalog = h.studio.managed.catalog!;
    catalog.available = false;
    catalog.customer_setup_only = true;
    catalog.customer_uploads = true;
    catalog.customer_compute = {
        owner: "customer",
        workspace: "home",
        provider: "aws",
        reference_suffix: "1234",
    };
    const approval = await reviewClusterFile();
    await expect
        .element(approval)
        .toHaveAccessibleName(/evaluation copy in orders/);
    await approval.click();
    catalog.compute!.profile_sha256 = "8".repeat(64);
    await expect.element(approval).not.toBeChecked();
    await approval.click();
    await button("Save and build evals").click();
    await expect
        .element(page.getByText("Evaluation ready", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText(/After activation/)).toBeVisible();
    const posts = writesOf(h.calls);
    expect(posts.map((p) => p.path)).toEqual(["/v1/data/eval-suites"]);
    expect(
        new Headers(posts[0].options.headers).get("X-Faraday-Profile-SHA256"),
    ).toBe("8".repeat(64));
    expect(JSON.parse(String(posts[0].options.body))).toMatchObject({
        project: "orders",
        approve_retained_copy: true,
    });
    await button("Compare replies blind").click();
    await vi.waitFor(() =>
        expect(h.studio.form?.title).toBe("Compare replies blind"),
    );
    expect(h.studio.form?.fields.map((f) => f.name)).toEqual([
        "models",
        "max_cases",
    ]);
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([
        "/v1/data/eval-suites",
    ]);
});

it("keeps data restrictions in setup mode", async () => {
    const { h } = connectedCluster("gcp");
    const catalog = h.studio.managed.catalog!;
    catalog.available = false;
    catalog.customer_setup_only = true;
    catalog.customer_uploads = false;
    const approval = await reviewClusterFile();
    await expect.element(approval).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

function pendingCompanyFile() {
    const { h } = connectedCluster("azure");
    Object.assign(h.studio.workspace!, {
        synthetic_only: true,
        workspace_role: "operator",
    });
    const catalog = h.studio.managed.catalog!;
    Object.assign(catalog, {
        customer_setup_only: true,
        available: false,
        synthetic_only: true,
        customer_uploads: false,
        reviewed_sft_only: true,
        customer_sft_only: true,
    });
    const next = {
        ...catalog,
        customer_setup_only: undefined,
        available: true,
        synthetic_only: false,
        customer_uploads: true,
        workspace_policy: {
            tenant: "synthetic",
            workspace_role: "operator",
            synthetic_only: false,
            eval_suites: false,
        },
    };
    const original = h.route;
    h.route = async (url, options) => {
        if (url === "/v1/managed-runs/catalog?include_workspace_policy=true")
            return h.response(200, next);
        if (url === "/v1/managed-runs") return h.response(200, { items: [] });
        return original(url, options);
    };
    return { h, next };
}

it("keeps a selected company file in the browser through activation until separate review", async () => {
    const { h } = pendingCompanyFile();
    await pick();
    await expect
        .element(page.getByText(/Only synthetic examples can be saved/))
        .toBeVisible();
    await button("Refresh profile").click();
    await expect.element(page.getByText(/ending in 4321/)).toBeVisible();
    await expect
        .element(page.getByText(/Only synthetic examples can be saved/))
        .not.toBeInTheDocument();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    const approval = page.getByRole("checkbox");
    await expect.element(approval).not.toBeChecked();
    expect(writesOf(h.calls)).toHaveLength(0);
    await approval.click();
    await button("Save and check evals").click();
    await expect.element(button("Start training on Azure AKS")).toBeVisible();
    const posts = writesOf(h.calls);
    expect(posts[0].path).toBe("/v1/data/reviewed-uploads");
    expect(
        new Headers(posts[0].options.headers).get("X-Faraday-Profile-SHA256"),
    ).toBe("c".repeat(64));
    expect(JSON.parse(String(posts[0].options.body))).toMatchObject({
        project: "orders",
        evidence_kind: "customer",
    });
    expect(posts.some((c) => c.path === "/v1/managed-runs")).toBe(false);
});

it.each([
    "profile",
    "project",
    "payer",
    "role",
    "tenant",
    "directory",
    "setup",
] as const)(
    "keeps the file private after a %s mismatch or restriction on refresh",
    async (change) => {
        const { h, next } = pendingCompanyFile();
        if (change === "profile")
            next.compute = { profile_sha256: "f".repeat(64) };
        if (change === "project") next.project = "other";
        if (change === "payer")
            next.customer_compute = {
                ...next.customer_compute!,
                reference_suffix: "1111",
            };
        if (change === "role") next.workspace_policy.workspace_role = "viewer";
        if (change === "tenant") next.workspace_policy.tenant = "different";
        if (change === "directory") next.workspace_policy.synthetic_only = true;
        if (change === "setup")
            Object.assign(next, {
                customer_setup_only: true,
                available: false,
                customer_uploads: false,
                synthetic_only: true,
                workspace_policy: {
                    ...next.workspace_policy,
                    synthetic_only: true,
                },
            });
        await pick();
        await button("Refresh profile").click();
        await expect
            .element(page.getByText(/Only synthetic examples can be saved/))
            .toBeVisible();
        await expect.element(button("Refresh profile")).toBeEnabled();
        expect(h.studio.workspace!.synthetic_only).toBe(true);
        expect(h.studio.managed.catalog!.project).toBe("orders");
        expect(
            h.studio.managed.catalog!.customer_compute!.reference_suffix,
        ).toBe("4321");
        expect(h.studio.managed.catalog!.compute!.profile_sha256).toBe(
            "c".repeat(64),
        );
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

async function reviewClusterFile() {
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    return page.getByRole("checkbox");
}

it.each([
    ["azure", "Azure AKS"],
    ["gcp", "Google Cloud GKE"],
    ["kubernetes", "Kubernetes"],
] as const)(
    "reviews the connected cluster and explicitly starts on %s",
    async (provider, label) => {
        const { h, detail } = connectedCluster(provider);
        const approval = await reviewClusterFile();
        await expect.element(approval).toBeEnabled();
        await expect.element(page.getByText(/ending in 4321/)).toBeVisible();
        await approval.click();
        await button("Save and check evals").click();
        const start = button("Start training on " + label);
        await expect.element(start).toBeEnabled();
        await expect
            .element(page.getByRole("combobox", { name: "GPU", exact: true }))
            .not.toBeInTheDocument();
        await expect.element(button("Start training")).not.toBeInTheDocument();
        await expect.element(page.getByText(/ending in 4321/)).toBeVisible();
        const posts = writesOf(h.calls);
        expect(posts.map((c) => c.path)).toEqual([
            "/v1/data/reviewed-uploads",
            "/v1/data/datasets/" + "d".repeat(64) + "/eval-check",
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
        ]);
        const pin = "X-Faraday-Profile-SHA256";
        expect(new Headers(posts[0].options.headers).get(pin)).toBe(
            "c".repeat(64),
        );
        expect(
            JSON.parse(String(posts[2].options.body)).instance_type,
        ).toBeUndefined();
        await start.click();
        await vi.waitFor(() => expect(detail).toHaveBeenCalledOnce());
        const submitted = writesOf(h.calls).filter(
            (c) => c.path === "/v1/managed-runs",
        );
        expect(submitted).toHaveLength(1);
        expect(new Headers(submitted[0].options.headers).get(pin)).toBe(
            "c".repeat(64),
        );
    },
);

it.each([
    ["missing", "Set up budget"],
    ["paused", "Review budget"],
] as const)(
    "keeps the checked dataset when its budget becomes %s during evals",
    async (status, action) => {
        const { h } = connectedCluster("azure");
        const catalog = h.studio.managed.catalog!;
        catalog.customer_budget = { name: "orders", status: "ready" };
        vi.mocked(h.studio.refresh).mockImplementationOnce(async () => {
            catalog.customer_budget = { name: "orders", status };
        });
        await (await reviewClusterFile()).click();
        await button("Save and check evals").click();
        await expect.element(button(action)).toBeVisible();
        await expect.element(button("Review run")).toBeDisabled();
        expect(writesOf(h.calls)).toHaveLength(2);
        if (status === "missing") {
            await button(action).click();
            expect(h.studio.form?.title).toBe("Set up inference budget");
            h.studio.closeForm();
        } else {
            await button(action).click();
            expect(h.studio.openDetail).toHaveBeenCalledOnce();
        }
        catalog.customer_budget = { name: "orders", status: "ready" };
        await button("Review run").click();
        await expect
            .element(button("Start training on Azure AKS"))
            .toBeEnabled();
        expect(writesOf(h.calls).map((c) => c.path)).toEqual([
            "/v1/data/reviewed-uploads",
            "/v1/data/datasets/" + "d".repeat(64) + "/eval-check",
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
        ]);
    },
);

it.each(["quote", "launch"])(
    "reloads budget controls after a late %s conflict without resubmitting",
    async (stage) => {
        const { h } = connectedCluster("azure");
        const catalog = h.studio.managed.catalog!;
        catalog.customer_budget = { name: "orders", status: "ready" };
        const route = h.route;
        h.route = async (url, opts) => {
            if (
                stage === "quote"
                    ? url.startsWith("/v1/managed-runs/prepare")
                    : url === "/v1/managed-runs" && opts.method === "POST"
            )
                return h.response(409, {
                    detail: "The managed inference budget is paused.",
                });
            if (url === "/v1/managed-runs/catalog")
                return h.response(200, {
                    ...catalog,
                    customer_budget: { name: "orders", status: "paused" },
                });
            return route(url, opts);
        };
        await (await reviewClusterFile()).click();
        await button("Save and check evals").click();
        if (stage === "launch")
            await button("Start training on Azure AKS").click();
        await expect.element(button("Review budget")).toBeVisible();
        await expect.element(button("Review run")).toBeDisabled();
        expect(writesOf(h.calls)).toHaveLength(stage === "launch" ? 4 : 3);
        expect(h.studio.managed.pending).toBeNull();
    },
);

it("saves and stops on a customer GPU pool without silently adding requests", async () => {
    const { h } = connectedCluster("azure");
    const catalog = h.studio.managed.catalog!;
    catalog.save_after_evaluation = true;
    catalog.compute = { ...catalog.compute, serve_saved: true };
    const approval = await reviewClusterFile();
    await approval.click();
    await button("Save and check evals").click();
    const choice = page.getByLabelText("After evaluation");
    await openSettings();
    await choice.selectOptions("0");
    await expect.element(page.getByText(/No inference hold/)).toBeVisible();
    await expect.element(choice).toHaveValue("0");
    await page.getByLabelText("Time limit per stage").selectOptions("600");
    await expect.element(button("Start training on Azure AKS")).toBeEnabled();
    const posts = writesOf(h.calls);
    expect(JSON.parse(String(posts.at(-1)?.options.body))).toMatchObject({
        stage_limit_seconds: 600,
        serving_requests: 0,
    });
    expect(posts.filter((c) => c.path === "/v1/managed-runs")).toHaveLength(0);
});
it("requires a permitted connected cluster in this workspace before sending company rows", async () => {
    const { h } = connectedCluster("azure");
    const catalog = h.studio.managed.catalog!;
    const account = catalog.customer_compute!;
    catalog.customer_uploads = undefined;
    const approval = await reviewClusterFile();
    await expect.element(approval).toBeDisabled();
    catalog.customer_uploads = false;
    await expect.element(approval).toBeDisabled();
    account.workspace = "ws-a1234567890abcde";
    catalog.customer_uploads = true;
    await expect.element(approval).toBeDisabled();
    account.workspace = "home";
    await expect.element(approval).toBeEnabled();
    await approval.click();
    const save = button("Save and check evals");
    await expect.element(save).toBeEnabled();
    catalog.compute!.profile_sha256 = "f".repeat(64);
    await expect.element(save).toBeDisabled();
    await expect.element(approval).not.toBeChecked();
    catalog.compute!.profile_sha256 = "c".repeat(64);
    await expect.element(approval).not.toBeChecked();
    await approval.click();
    account.reference_suffix = "1234";
    await expect.element(save).toBeDisabled();
    await expect.element(approval).not.toBeChecked();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("pauses before quoting if the connected cluster changed during evaluation", async () => {
    const { h } = connectedCluster("gcp");
    const approval = await reviewClusterFile();
    await approval.click();
    vi.mocked(h.studio.refresh).mockImplementationOnce(async () => {
        h.studio.managed.catalog!.customer_compute!.reference_suffix = "1234";
    });
    await button("Save and check evals").click();
    await expect
        .element(page.getByText(/Dataset saved. Compute settings changed/))
        .toBeVisible();
    await expect.element(page.getByText(/ending in 1234/)).toBeVisible();
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([
        "/v1/data/reviewed-uploads",
        "/v1/data/datasets/" + "d".repeat(64) + "/eval-check",
    ]);
    await button("Review run").click();
    await expect
        .element(button("Start training on Google Cloud GKE"))
        .toBeEnabled();
    expect(writesOf(h.calls)).toHaveLength(3);
});

it("drops the quote when a connected cluster changes after review", async () => {
    const { h } = connectedCluster("azure");
    const approval = await reviewClusterFile();
    await approval.click();
    await button("Save and check evals").click();
    const start = button("Start training on Azure AKS");
    await expect.element(start).toBeEnabled();
    h.studio.managed.catalog!.customer_compute!.reference_suffix = "1234";
    await expect.element(start).not.toBeInTheDocument();
    await expect.element(button("Review run")).toBeEnabled();
    expect(writesOf(h.calls).some((c) => c.path === "/v1/managed-runs")).toBe(
        false,
    );
});

it("shows monthly storage and prior commitments before upload without combining gaps", async () => {
    const { h } = show();
    const { studio } = h;
    studio.workspaceId = "ws-a1234567890abcde";
    studio.workspace!.workspace_role = "admin";
    studio.session = { ...companySession(), tenant: studio.workspaceId };
    studio.token = "";
    const catalog = studio.managed.catalog!;
    catalog.minimum_text_compute_usd = "1.565500";
    catalog.compute_allowance = {
        available_usd: "5.000000",
        active_runs: 0,
        max_active_runs: 1,
    };
    const project = {
        reason: "project" as const,
        required_usd: "1.566500",
        available_usd: "1.566499",
        over_limit_usd: "0.000000",
        shortfall_usd: "0.000001",
    };
    catalog.minimum_text_budget_blocks = [
        {
            ...project,
            reason: "workspace",
            available_usd: "0.000000",
            over_limit_usd: "0.100000",
            shortfall_usd: "1.666500",
        },
        project,
    ];
    const info = page.getByRole("complementary", { name: "Training budget" });
    await page
        .getByText("Monthly project budget · orders · $0.000001 short")
        .click();
    await expect.element(info).toHaveTextContent("$1.5665 needed");
    await expect.element(info).toHaveTextContent("$1.566499 available");
    await expect.element(info).toHaveTextContent("Includes checkpoint storage");
    await page.getByText("Monthly workspace budget · $1.6665 short").click();
    await expect.element(info).toHaveTextContent("$0.1 already over the limit");
    await expect.element(info).toHaveTextContent("These limits overlap");
    const link = page.getByRole("link", { name: "Open Budgets in a new tab" });
    await expect
        .element(link)
        .toHaveAttribute(
            "href",
            "/studio/budgets?workspace=ws-a1234567890abcde",
        );
    await expect.element(link).toHaveAttribute("target", "_blank");
    studio.token = "t".repeat(64);
    await expect.element(link).not.toBeInTheDocument();
    studio.workspace!.workspace_role = "operator";
    await expect.element(info).toHaveTextContent("Ask a workspace admin");
    expect(writesOf(h.calls)).toHaveLength(0);
    await pick();
    await expect.element(page.getByLabelText("Dataset name")).toBeVisible();
    for (const invalid of [
        null,
        [project, project],
        [{ ...project, shortfall_usd: "0.01" }],
    ]) {
        catalog.minimum_text_budget_blocks = invalid;
        await expect
            .element(info)
            .toHaveTextContent("Monthly budget check unavailable");
    }
    catalog.minimum_text_budget_blocks = [];
    await expect.element(info).not.toBeInTheDocument();
});

it("rechecks the same profile without retargeting, sending or clearing the file", async () => {
    const { h } = show();
    const { studio } = h;
    const current = studio.managed.catalog!;
    current.minimum_text_compute_usd = "1.565500";
    current.compute_allowance = {
        available_usd: "3.50",
        active_runs: 0,
        max_active_runs: 1,
    };
    current.minimum_text_budget_blocks = [
        {
            reason: "workspace",
            required_usd: "1.565500",
            available_usd: "0.000000",
            shortfall_usd: "1.565500",
            over_limit_usd: "0.000000",
        },
    ];
    await pick();
    const name = page.getByLabelText("Dataset name");
    await name.fill("custom-name");
    const recheck = button("Recheck budget");
    const updated = { ...current, minimum_text_budget_blocks: [] };
    let reply = 0;
    h.route = async (path) => {
        if (path !== "/v1/managed-runs/catalog") throw new Error(path);
        reply++;
        if (reply === 1) return h.response(503, {});
        if (reply === 2)
            return h.response(200, {
                ...updated,
                compute: { profile_sha256: "d".repeat(64) },
            });
        if (reply === 3)
            return h.response(200, {
                ...updated,
                compute_allowance: undefined,
            });
        if (reply === 4)
            return h.response(200, {
                ...updated,
                compute_allowance: {
                    ...updated.compute_allowance,
                    available_usd: "1e3",
                },
            });
        return h.response(200, updated);
    };
    for (let n = 0; n < 4; n++) {
        await recheck.click();
        await expect.element(recheck).toBeEnabled();
        expect(studio.managed.catalog).toBe(current);
    }
    await recheck.click();
    await expect.element(recheck).not.toBeInTheDocument();
    await expect.element(name).toHaveValue("custom-name");
    expect(reply).toBe(5);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("distinguishes unknown compute, active holds and an operator shortfall before upload", async () => {
    const { h } = show();
    const { studio } = h;
    const original = studio.managed.catalog!;
    const info = page.getByRole("complementary", { name: "Training budget" });
    const catalog = {
        ...original,
        minimum_text_compute_usd: "1.665500",
        minimum_text_budget_blocks: [],
    };
    for (const available_usd of [
        undefined,
        "bad",
        "1e2",
        "0.0000001",
        "1000000001",
    ]) {
        studio.managed.catalog = {
            ...catalog,
            compute_allowance: {
                available_usd,
                active_runs: 0,
                max_active_runs: 1,
            },
        };
        await expect
            .element(info)
            .toHaveTextContent("Compute allowance unverified");
        await expect.element(info).not.toHaveTextContent("short by");
    }
    const short = {
        ...catalog,
        compute_allowance: {
            available_usd: "1.546250",
            active_runs: 0,
            max_active_runs: 1,
        },
        compute_holds: {
            active_usd: "0",
            finished: {
                run_count: 0,
                items: [],
                total_usd: "0",
                training_usd: "0",
                serving_usd: "0",
            },
        },
    };
    studio.managed.catalog = short;
    await expect
        .element(info)
        .toHaveTextContent("Compute allowance short by $0.11925");
    await expect.element(info).toHaveTextContent("Ask the operator");
    await expect.element(info).not.toHaveTextContent("Review holds");
    studio.managed.catalog = {
        ...short,
        compute_holds: { ...short.compute_holds, active_usd: "0.30" },
    };
    await expect.element(info).toHaveTextContent("Recheck when they finish");
    await expect.element(info).not.toHaveTextContent("Ask the operator");
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("shows an unfunded LoRA minimum before an upload without blocking data review", async () => {
    const { h } = show();
    const { studio } = h;
    const original = studio.managed.catalog!;
    studio.workspaceId = "ws-a1234567890abcde";
    studio.workspace = { ...studio.workspace!, workspace_role: "admin" };
    studio.session = { ...companySession(), tenant: studio.workspaceId };
    studio.token = "";
    const floor = {
        ...original,
        minimum_text_compute_usd: "1.665500",
        compute_allowance: {
            available_usd: "1.250000",
            active_runs: 0,
            max_active_runs: 1,
        },
        compute_holds: {
            active_usd: "0",
            finished: {
                run_count: 2,
                items: [],
                training_usd: "1.000000",
                serving_usd: "1.500000",
                total_usd: "2.500000",
            },
        },
    };
    studio.managed.catalog = floor;
    const info = page.getByRole("complementary", { name: "Training budget" });
    await page.getByText("Compute allowance short by $0.4155").click();
    await expect.element(info).toHaveTextContent("$1.6655");
    await expect.element(info).toHaveTextContent("$1.25 available");
    const link = page.getByRole("link", { name: "Review holds in a new tab" });
    await expect
        .element(link)
        .toHaveAttribute(
            "href",
            "/studio/budgets?workspace=ws-a1234567890abcde&review=compute",
        );
    await expect.element(link).toHaveAttribute("target", "_blank");
    await pick();
    await expect.element(page.getByLabelText("Dataset name")).toBeVisible();
    studio.token = "t".repeat(64);
    await expect.element(link).not.toBeInTheDocument();
    studio.managed.catalog = {
        ...floor,
        compute_allowance: {
            ...floor.compute_allowance,
            available_usd: "1.665499",
        },
    };
    await expect.element(info).toHaveTextContent("short by $0.000001");
    for (const value of ["1.665500", "1.7"]) {
        studio.managed.catalog = {
            ...floor,
            compute_allowance: {
                ...floor.compute_allowance,
                available_usd: value,
            },
        };
        await expect.element(info).not.toBeInTheDocument();
    }
    studio.managed.catalog = original;
    await expect.element(info).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("can save draft data with a stopped controller while enforcing upload policy", async () => {
    const { h } = show(
        false,
        false,
        false,
        false,
        undefined,
        undefined,
        undefined,
        true,
    );
    const catalog = h.studio.managed.catalog;
    if (!catalog) throw new Error("Missing project");
    catalog.available = false;
    catalog.customer_uploads = false;
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Test data");
    const approve = page.getByRole("checkbox");
    await expect.element(approve).toBeDisabled();
    catalog.customer_uploads = true;
    await expect.element(approve).toBeEnabled();
    await approve.click();
    const save = button("Save and check evals");
    await expect.element(save).toBeEnabled();
    catalog.customer_uploads = false;
    await expect.element(save).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
    catalog.customer_uploads = true;
    await save.click();
    await expect.element(page.getByText("Review your draft")).toBeVisible();
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([
        "/v1/data/reviewed-uploads",
        "/v1/data/datasets/" + "d".repeat(64) + "/eval-check",
    ]);
});

it("reviews stock balance separately before submitting the selected order recipe", async () => {
    const { h, detail } = show(false, true, false, false, 0.95);
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await button("Include stock balance").click();
    await expect.element(button("Use original inputs")).toBeVisible();
    await openSettings();
    await page
        .getByRole("combobox", { name: "GPU", exact: true })
        .selectOptions("ml.g5.xlarge");
    await button("Review run").click();
    await expect.element(button("Use original inputs")).toBeVisible();
    const calls = writesOf(h.calls);
    expect(JSON.parse(String(calls.at(-1)?.options.body)).order_balance).toBe(
        true,
    );
    expect(calls.some((c) => c.path === "/v1/managed-runs")).toBe(false);
    await button("Start training").click();
    await vi.waitFor(() => expect(detail).toHaveBeenCalledOnce());
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body)).recipe
            .order_balance,
    ).toBe("v1");
});

it("projects only approved examples and asks separately before paying for AWS", async () => {
    const { h, detail, close } = show();
    await pick();
    await expect.element(page.getByText("60 ready")).toBeVisible();
    await page.getByText("Why rows were excluded").click();
    await expect.element(page.getByText(/Duplicate question/)).toBeVisible();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    const consent = page.getByRole("checkbox");
    await consent.click();
    await button("Exclude row 2").click();
    await expect.element(consent).not.toBeChecked();
    await expect.element(button("Save and check evals")).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
    await consent.click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const posts = writesOf(h.calls);
    expect(posts.map((p) => p.path)).toEqual([
        "/v1/data/reviewed-uploads",
        "/v1/data/datasets/" + "d".repeat(64) + "/eval-check",
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
    ]);
    const data = String(posts[0].options.body);
    expect(data).not.toMatch(/private-account|buyer@|Order 1 has|omit/);
    expect(JSON.parse(data).rows).toHaveLength(59);
    expect(JSON.parse(data).evidence_kind).toBe("customer");
    expect(JSON.parse(data).rows[0].group).toMatch(/^[a-f0-9]{64}$/);
    await button("Start training").click();
    await vi.waitFor(() => expect(detail).toHaveBeenCalledOnce());
    expect(close).toHaveBeenCalledOnce();
    expect(writesOf(h.calls)).toHaveLength(4);
    expect(
        new Headers(writesOf(h.calls).at(-1)?.options.headers).get(
            "X-Faraday-Profile-SHA256",
        ),
    ).toBe("c".repeat(64));
});
it("requires another review when the profile changes before an upload starts", async () => {
    const { h, detail } = show();
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    h.studio.managed.catalog!.compute = { profile_sha256: "d".repeat(64) };
    await button("Start training").click();
    await expect
        .element(page.getByText(/Compute settings changed/))
        .toBeVisible();
    await expect.element(button("Review run")).toBeEnabled();
    expect(
        writesOf(h.calls).filter((c) => c.path === "/v1/managed-runs"),
    ).toHaveLength(0);
    expect(detail).not.toHaveBeenCalled();
});
it("resets the quote when the GPU changes and submits only the reviewed placement", async () => {
    const { h, detail } = show();
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body)),
    ).not.toHaveProperty("instance_type");
    await openSettings();
    await page
        .getByRole("combobox", { name: "GPU", exact: true })
        .selectOptions("ml.g5.xlarge");
    await expect.element(button("Start training")).not.toBeInTheDocument();
    await button("Review run").click();
    await expect.element(button("Start training")).toBeEnabled();
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body))
            .instance_type,
    ).toBe("ml.g5.xlarge");
    await button("Start training").click();
    await vi.waitFor(() => expect(detail).toHaveBeenCalledOnce());
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body))
            .instance_type,
    ).toBe("ml.g5.xlarge");
});
it.each(["accept", "decline", "changed"])(
    "offers only the reviewed retry after upload (%s)",
    async (mode) => {
        const { h, detail } = show(true);
        const route = h.route;
        const offer = retryReview(32, "c".repeat(64));
        if (mode === "changed") offer.capacity_retry.workflow.minimum = 0.1;
        h.route = async (url, options) => {
            const reply = await route(url, options);
            if (url.endsWith("&include_capacity_retry=true"))
                return h.response(200, { ...(await reply.json()), ...offer });
            return reply;
        };
        await button("Try a messy sample").click();
        await page.getByRole("checkbox").click();
        await button("Save and check evals").click();
        const start = button("Start training");
        await expect.element(start).toBeEnabled();
        const retry = page.getByRole("checkbox", { name: /Retry once/ });
        if (mode === "changed") {
            await expect.element(retry).not.toBeInTheDocument();
        } else {
            await expect.element(retry).not.toBeChecked();
            await expect
                .element(page.getByText(/\$3.94 total limit with retry/))
                .toBeVisible();
            const headline = (usd: string) =>
                expect
                    .element(page.getByText(usd, { exact: true }))
                    .toBeVisible();
            await headline("$2.69");
            await retry.click();
            await headline("$3.94");
            if (mode === "decline") {
                await retry.click();
                await headline("$2.69");
            }
        }
        expect(
            writesOf(h.calls).filter((c) => c.path === "/v1/managed-runs"),
        ).toHaveLength(0);
        await start.click();
        await vi.waitFor(() => expect(detail).toHaveBeenCalledOnce());
        const post = writesOf(h.calls).at(-1)!;
        expect(post.path).toBe("/v1/managed-runs");
        expect(JSON.parse(String(post.options.body)).capacity_retry_usd).toBe(
            mode === "accept" ? "1.250000" : undefined,
        );
        const plan =
            mode === "accept" ? offer.capacity_retry.workflow : offer.workflow;
        expect(
            new Headers(post.options.headers).get("X-Faraday-Workflow-SHA256"),
        ).toBe(plan.version_sha256);
    },
);

it("shows the missing shipment threshold before reserving a GPU", async () => {
    const { h } = show(true, false, false, false, null);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(page.getByText(/Training is blocked/)).toBeVisible();
    await expect.element(button("Start training")).toBeDisabled();
    expect(writesOf(h.calls).at(-1)?.path).toBe(
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
    );
});

it("keeps a real file on device in synthetic-only workspaces", async () => {
    const { h } = show(true);
    await pick();
    await expect.element(page.getByText(/limited to synthetic/)).toBeVisible();
    await expect.element(page.getByRole("checkbox")).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
    await button("Change file").click();
    await button("Try a messy sample").click();
    await expect.element(page.getByRole("checkbox")).toBeEnabled();
});

it("keeps short answers optional for company files and replaces the quote before launch", async () => {
    const { h } = show(false, true);
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    const quick = page.getByRole("checkbox", { name: "Short answers" });
    await openSettings();
    await expect.element(quick).not.toBeChecked();
    await expect.element(button("Start training")).toBeEnabled();
    await quick.click();
    await expect.element(button("Start training")).toBeEnabled();
    const posts = writesOf(h.calls);
    expect(posts).toHaveLength(4);
    expect(
        JSON.parse(String(posts[2].options.body)).short_answers,
    ).toBeUndefined();
    expect(JSON.parse(String(posts[3].options.body))).toMatchObject({
        model: "qwen3-06b",
        short_answers: true,
        max_steps: 64,
    });
    await button("Start training").click();
    const launch = JSON.parse(String(writesOf(h.calls)[4].options.body));
    expect(launch).toMatchObject({
        model: "qwen3-06b",
        recipe: { max_steps: 64, max_length: 512 },
        evaluation: { max_tokens: 32, min_score: 1 },
    });
});

it("reviews LoRA edits on the saved dataset and starts only the exact new recipe", async () => {
    const { h, detail } = show(true);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const last = () =>
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body));
    expect(last().max_steps).toBeUndefined();
    await openSettings();
    await page.getByText(/LoRA settings/).click();
    const batch = page.getByLabelText("Batch size");
    await batch.fill("33");
    await expect.element(page.getByRole("alert")).toHaveTextContent(/1 to 32/);
    await expect.element(button("Start training")).not.toBeInTheDocument();
    await expect.element(button("Review run")).toBeDisabled();
    await batch.fill("8");
    await page.getByLabelText("Gradient accumulation").fill("4");
    await page.getByRole("spinbutton", { name: "Training steps" }).fill("950");
    await page.getByLabelText("LoRA rank").fill("8");
    expect(writesOf(h.calls)).toHaveLength(3);
    await button("Review run").click();
    await expect.element(button("Start training")).toBeEnabled();
    const expected = {
        max_steps: 950,
        batch_size: 8,
        lora_rank: 8,
        gradient_accumulation_steps: 4,
    };
    expect(last()).toMatchObject(expected);
    const id = last().id;
    await button("Start training").click();
    await vi.waitFor(() => expect(detail).toHaveBeenCalledOnce());
    expect(last()).toMatchObject({ id, recipe: expected });
});

it("rejects an estimate for another batch size and clears overrides on reset", async () => {
    const { h } = show(true, false, false, true);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    await openSettings();
    await page.getByText(/LoRA settings/).click();
    await page.getByLabelText("Batch size").fill("8");
    await button("Review run").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Settings changed");
    await expect.element(button("Start training")).not.toBeInTheDocument();
    await button("Reset to defaults").click();
    await button("Review run").click();
    await expect.element(button("Start training")).toBeEnabled();
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body)).batch_size,
    ).toBeUndefined();
    expect(
        writesOf(h.calls).filter((c) => c.path === "/v1/managed-runs"),
    ).toHaveLength(0);
});

it("quotes the compact preset for the synthetic practice file without spending", async () => {
    const { h } = show(true, true);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await openSettings();
    await expect
        .element(page.getByRole("checkbox", { name: "Short answers" }))
        .toBeChecked();
    await expect.element(button("Start training")).toBeEnabled();
    await expect
        .element(page.getByText(/LoRA settings/))
        .not.toBeInTheDocument();
    const posts = writesOf(h.calls);
    expect(posts).toHaveLength(3);
    expect(JSON.parse(String(posts[2].options.body))).toMatchObject({
        model: "qwen3-06b",
        short_answers: true,
        max_steps: 64,
    });
});

it("re-quotes each GPU stop choice and submits exactly the reviewed limit", async () => {
    const { h } = show(true);
    await button("Try feedback pairs").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    const choice = page.getByLabelText("After evaluation");
    await expect.element(choice).toBeEnabled();
    await openSettings();
    await choice.selectOptions("4");
    await expect.element(page.getByText(/for 4 requests/)).toBeVisible();
    await expect.element(choice).toHaveValue("4");
    await expect
        .element(page.getByLabelText("Time limit per stage"))
        .not.toBeInTheDocument();
    await choice.selectOptions("0");
    await expect.element(page.getByText(/No inference hold/)).toBeVisible();
    await expect.element(choice).toHaveValue("0");
    await page.getByLabelText("Time limit per stage").selectOptions("720");
    await expect.element(button("Start training")).toBeEnabled();
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body)),
    ).toMatchObject({
        stage_limit_seconds: 720,
        serving_requests: 0,
    });
    await button("Start training").click();
    const posts = writesOf(h.calls);
    expect(posts.at(-1)?.path).toBe("/v1/managed-runs");
    expect(JSON.parse(String(posts.at(-1)?.options.body))).toMatchObject({
        serving_requests: 0,
        training_timeout_seconds: 720,
        serving_seconds: 720,
    });
});

it("refreshes changed GPU prices without saving the uploaded data twice", async () => {
    const { h } = show(true);
    const catalog = h.studio.managed.catalog!;
    catalog.customer_compute = {
        owner: "customer",
        workspace: "home",
        provider: "aws",
        reference_suffix: "4321",
    };
    catalog.compute_rate!.gpu_rates = gpuRates();
    const route = h.route;
    const fresh = gpuRates("1.5");
    let refreshes = 0;
    h.route = async (path, options) => {
        if (path.startsWith("/v1/managed-runs/catalog")) {
            refreshes++;
            return h.response(200, {
                ...catalog,
                compute_rate: { ...catalog.compute_rate, gpu_rates: fresh },
            });
        }
        const reply = await route(path, options);
        if (
            path !==
            "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true"
        )
            return reply;
        const quote = await reply.json();
        const n = quote.request.serving_requests;
        return h.response(200, {
            ...quote,
            workflow: budgetReview(n, n).workflow,
            gpu_rates: fresh,
        });
    };
    await button("Try feedback pairs").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    const start = button("Start training");
    await expect.element(page.getByText(/GPU prices changed/)).toBeVisible();
    await expect.element(start).not.toBeInTheDocument();
    expect(refreshes).toBe(1);
    await button("Review run").click();
    await expect.element(start).toBeEnabled();
    await openSettings();
    await page.getByText(/^GPU prices ·/).click();
    await expect
        .element(page.getByText(/ml.g5.xlarge · Training \$1\.5\/h/))
        .toBeVisible();
    const posts = () => writesOf(h.calls);
    expect(
        posts().filter((c) => c.path === "/v1/data/reviewed-uploads"),
    ).toHaveLength(1);
    expect(posts().filter((c) => c.path.endsWith("/eval-check"))).toHaveLength(
        1,
    );
    expect(posts().some((c) => c.path === "/v1/managed-runs")).toBe(false);
    await start.click();
    const submitted = posts().filter((c) => c.path === "/v1/managed-runs");
    expect(submitted).toHaveLength(1);
    expect(
        new Headers(submitted[0].options.headers).get(
            "X-Faraday-Workflow-SHA256",
        ),
    ).toBe(budgetReview(32, 32).workflow.version_sha256);
});

it.each([false, true])(
    "rechecks only the request count for the same approved upload (changed eval %s)",
    async (changed) => {
        const { h } = show(true);
        const route = h.route;
        const reviews: Record<string, unknown>[] = [];
        h.route = async (path, options) => {
            const reply = await route(path, options);
            if (
                path !==
                "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true"
            )
                return reply;
            reviews.push(JSON.parse(String(options.body)));
            const quote = await reply.json();
            const preview = budgetReview(quote.request.serving_requests, 2);
            if (changed && reviews.length > 1)
                preview.workflow.stages.evaluation = "other";
            return h.response(200, { ...quote, ...preview });
        };
        await button("Try feedback pairs").click();
        await page.getByRole("checkbox").click();
        await button("Save and check evals").click();
        const start = button("Start training");
        await expect
            .element(page.getByText("Inference requests · 2 of 32"))
            .toBeVisible();
        await expect.element(page.getByText(/\$2\.39 maximum/)).toBeVisible();
        await expect.element(start).not.toBeInTheDocument();
        await button("Use 2 requests and recheck").click();
        await expect.poll(() => reviews.length).toBe(2);
        expect(reviews[1]).toEqual({
            ...reviews[0],
            id: expect.any(String),
            serving_requests: 2,
        });
        expect(reviews[1].id).not.toBe(reviews[0].id);
        await expect
            .element(page.getByLabelText("After evaluation"))
            .toHaveValue("2");
        const posts = () => writesOf(h.calls);
        expect(
            posts().filter((c) => c.path === "/v1/data/reviewed-uploads"),
        ).toHaveLength(1);
        expect(
            posts().filter((c) => c.path.endsWith("/eval-check")),
        ).toHaveLength(1);
        expect(posts().some((c) => c.path === "/v1/managed-runs")).toBe(false);
        if (changed) {
            await expect
                .element(page.getByText(/Settings changed/))
                .toBeVisible();
            await expect.element(start).not.toBeInTheDocument();
            return;
        }
        await openSettings();
        await expect.element(page.getByText(/for 2 requests/)).toBeVisible();
        await start.click();
        const submitted = posts().filter((c) => c.path === "/v1/managed-runs");
        expect(submitted).toHaveLength(1);
        expect(JSON.parse(String(submitted[0].options.body))).toMatchObject({
            id: reviews[1].id,
            serving_requests: 2,
            recipe: { method: "dpo" },
        });
        expect(
            new Headers(submitted[0].options.headers).get(
                "X-Faraday-Workflow-SHA256",
            ),
        ).toBe(budgetReview(2, 2).workflow.version_sha256);
    },
);

it("requires a full test quote before starting DPO with new wording", async () => {
    const reserved = "f".repeat(64);
    const { h } = show(true, false, false, false, undefined, undefined, {
        recipe: {
            ...thresholdRecipe,
            pairs: true,
            wording_test: { style: "fields", count: 120 },
        },
        data: {
            count: 180,
            metric: "exact_match",
            evidence_kind: "synthetic",
            labels: null,
            edge_cases: 95,
            model_requests: 0,
            wording_test: {
                count: 120,
                seed: 43,
                shares_test_group: false,
                first_test_row: 13,
                last_test_row: 132,
                counts: { train: 38, dev: 10, test: 132 },
            },
            rows: Array.from({ length: 180 }, (_, i) => ({
                row: i + 1,
                prompt: "Request " + i,
                answer: i % 2 ? "pass" : "review",
                rejected: i % 2 ? "review" : "pass",
                group: i < 60 ? i.toString(16).padStart(64, "0") : reserved,
            })),
        },
    });
    await page
        .getByRole("checkbox", { name: /I reviewed the retained rows/ })
        .click();
    await button("Save and build evals").click();
    await expect.element(page.getByText(/Settings changed/)).toBeVisible();
    expect(writesOf(h.calls).some((c) => c.path === "/v1/managed-runs")).toBe(
        false,
    );
    await button("Review run").click();
    await expect.element(button("Start training")).toBeEnabled();
    const posts = writesOf(h.calls).map((c) =>
        JSON.parse(String(c.options.body)),
    );
    expect(posts[0].test_only_group).toBe(reserved);
    expect(posts.at(-1)).toMatchObject({
        method: "dpo",
        full_test_split: true,
    });
});

it("checks the development split before opening a blind comparison for an upload", async () => {
    const { h } = show(true);
    await button("Try feedback pairs").click();
    await expect.element(page.getByText("60 ready")).toBeVisible();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const normal = h.route;
    h.route = async (url, options) =>
        url === "/v1/environments/from-dataset"
            ? h.response(201, {
                  id: "b".repeat(64),
                  dataset_id: "d".repeat(64),
                  files: { "dev.tasks.jsonl": "c".repeat(64) },
              })
            : normal(url, options);
    await openTools();
    await button("Compare replies blind").click();
    await expect
        .element(page.getByText(/development examples changed/))
        .toBeVisible();
    expect(h.studio.form).toBeNull();
    expect(writesOf(h.calls).at(-1)?.path).toBe(
        "/v1/environments/from-dataset",
    );
});

it("uses pairs for DPO and prices the reward step separately before RLHF", async () => {
    const { h } = show(true);
    await button("Try feedback pairs").click();
    await expect.element(page.getByText("60 ready")).toBeVisible();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const writes = () =>
        writesOf(h.calls)
            .filter((c) => !c.path.endsWith("/eval-check"))
            .map((c) => JSON.parse(String(c.options.body)));
    expect(writes()[0].rows[0]).toMatchObject({
        answer: "access",
        rejected: "billing",
    });
    expect(writes()[1]).toMatchObject({ method: "dpo", model: "preference" });
    await page.getByLabelText("Training method").selectOptions("reward");
    await openSettings();
    await expect.element(page.getByText(/RLHF step 1/)).toBeVisible();
    expect(writes()[2]).toMatchObject({
        method: "reward",
        model: "reward-base",
        feedback_origin: "synthetic",
    });
    expect(writes()).toHaveLength(3);
    h.studio.endpoints = [
        endpoint("ours"),
        endpoint("baseline", {
            provider: "anthropic",
            tool_calling: "disabled",
        }),
    ];
    await openTools();
    await button("Compare models").click();
    await vi.waitFor(() =>
        expect(h.studio.form?.title).toBe("Benchmark models"),
    );
    const fields = h.studio.form!.fields;
    expect(fields.find((f) => f.name === "protocol")?.value).toBe(
        "direct_answer",
    );
    expect(fields.find((f) => f.name === "split")?.value).toBe("dev");
    expect(writes()[3]).toEqual({
        dataset: "d".repeat(64),
        approve_retained_copy: true,
    });
    expect(writes()).toHaveLength(4);
});

it("repairs a missing answer and combines fields without sending the raw export", async () => {
    const { h } = show();
    const raw = [
        "ID,Question,SKU,Approved answer,Notes",
        "1,Restock,001,yes,do-not-send",
        "2,Restock,002,no,do-not-send",
        "3,Partial,003,,do-not-send",
        "4,Email buyer@example.invalid,004,manual,do-not-send",
    ].join("\n");
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(new File([raw], "internal.csv"));
    await page.getByText("Additional input fields").click();
    await button("+ SKU").click();
    await expect.element(page.getByText("2 ready")).toBeVisible();
    await button("Mask contact details").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Policy");
    const consent = page.getByRole("checkbox");
    await consent.click();
    await page.getByText("Why rows were excluded").click();
    await button("Fix row 4").click();
    await expect.element(consent).not.toBeChecked();
    await expect.element(consent).toBeDisabled();
    await page
        .getByRole("textbox", { name: "Approved answer" })
        .fill("pending");
    await button("Apply and recheck").click();
    await expect.element(page.getByText("4 ready")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    await consent.click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const payload = String(writesOf(h.calls)[0].options.body);
    expect(payload).not.toMatch(/do-not-send|buyer@|internal.csv|Notes/);
    expect(JSON.parse(payload).rows[2]).toMatchObject({
        prompt: '{"Question":"Partial","SKU":"003"}',
        answer: "pending",
    });
    expect(payload).toContain("[email]");
});

it("reviews generated inputs and replaces the original quote before launch", async () => {
    const { h } = show(true);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await openTools();
    await button("Preview examples").click();
    await expect.element(button("Start training")).not.toBeInTheDocument();
    await expect.element(button("Approve 0 for training")).toBeDisabled();
    const wrapped = page.getByText(/"request":"Order 1 has an active hold."/);
    await expect.element(button("Show full inputs")).toBeVisible();
    await expect.element(wrapped).not.toBeInTheDocument();
    await button("Show full inputs").click();
    await expect.element(wrapped).toBeVisible();
    await button("Show changes").click();
    await page.getByRole("checkbox", { name: "Use variant of row 2" }).click();
    await button("Approve 1 for training").click();
    await expect.element(page.getByText(/1 synthetic training/)).toBeVisible();
    await expect.element(button("Start training")).toBeEnabled();
    const posts = writesOf(h.calls);
    expect(posts.map((p) => p.path)).toEqual([
        "/v1/data/reviewed-uploads",
        "/v1/data/datasets/" + "d".repeat(64) + "/eval-check",
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
        "/v1/data/datasets/" + "d".repeat(64) + "/training-variants/preview",
        "/v1/data/datasets/" + "d".repeat(64) + "/training-variants",
        "/v1/data/datasets/" + "f".repeat(64) + "/eval-check",
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
    ]);
    expect(JSON.parse(String(posts[3].options.body)).recipe).toBe("auto");
    expect(JSON.parse(String(posts[4].options.body))).toEqual({
        selected: ["e".repeat(64)],
        recipe: "format-v1",
        approved_by: expect.any(String),
        approved_for_training: true,
    });
    expect(JSON.parse(String(posts[6].options.body)).dataset).toBe(
        "f".repeat(64),
    );
    await button("Start training").click();
    await vi.waitFor(() => expect(writesOf(h.calls)).toHaveLength(8));
    expect(
        JSON.parse(String(writesOf(h.calls)[7].options.body)).source.id,
    ).toBe("f".repeat(64));
});

it("blocks stale checks and retries the exact dataset without resaving or spending", async () => {
    const { h } = show(true, false, true);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent(/different dataset/);
    expect(writesOf(h.calls)).toHaveLength(2);
    await expect.element(button("Start training")).not.toBeInTheDocument();
    await button("Retry eval check").click();
    await expect.element(page.getByText(/7 of 10/)).toBeVisible();
    await expect
        .element(
            page.getByText(/10 development examples repeat training wording/),
        )
        .toBeVisible();
    await page.getByText("How this was checked").click();
    await expect
        .element(page.getByText(/Harbor 0.28.0 replayed 3/))
        .toBeVisible();
    await expect.element(button("Start training")).toBeEnabled();
    const path = "/v1/data/datasets/" + "d".repeat(64) + "/eval-check";
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([
        "/v1/data/reviewed-uploads",
        path,
        path,
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
    ]);
});

it("removes a leaked label in one click and requires review again", async () => {
    const { h } = show();
    const raw =
        "id,question,answer,Outcome\n1,Open,yes,YES\n2,Closed,no,no\n3,Ready,yes,yes";
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(new File([raw], "examples.csv"));
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Practice");
    const consent = page.getByRole("checkbox");
    await consent.click();
    await page.getByText("Additional input fields").click();
    await button("+ Outcome").click();
    await expect.element(consent).toBeDisabled();
    await button("Remove copied answers").click();
    await expect.element(consent).toBeEnabled();
    await expect.element(consent).not.toBeChecked();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("builds a dev benchmark and a LoRA quote without sending either job", async () => {
    const { h, detail } = show(true);
    h.studio.endpoints = [endpoint("baseline", {}, { enabled: true })];
    h.studio.managed.catalog!.auto_recipe = true;
    await button("Try feedback pairs").click();
    await page
        .getByRole("switch", {
            name: "Build a reusable evaluation environment",
        })
        .click();
    await page
        .getByRole("switch", { name: "Try to improve the prompt" })
        .click();
    await page.getByRole("checkbox").click();
    await button("Save and build evals").click();
    await expect.element(button("Review benchmark")).toBeEnabled();
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(3);
    expect(JSON.parse(String(writes[1].options.body))).toMatchObject({
        approve_retained_copy: true,
        benchmark: {
            split: "dev",
            protocol: "direct_answer",
            prompt_search: true,
            models: ["baseline"],
            max_requests: 15,
            max_cases: 5,
        },
    });
    expect(JSON.parse(String(writes[2].options.body))).toMatchObject({
        method: "auto",
        model: "preference",
    });
    await button("Review benchmark").click();
    await vi.waitFor(() =>
        expect(detail).toHaveBeenCalledWith(
            expect.objectContaining({ view: "environment-preview" }),
        ),
    );
    expect(writesOf(h.calls)).toHaveLength(3);
});

it("pairs the current model and candidate in the reviewed upload with a per-task target", async () => {
    const { h } = show(true);
    h.studio.endpoints = ["current", "new"].map((n) =>
        endpoint(n, {}, { enabled: true }),
    );
    await button("Try feedback pairs").click();
    await page
        .getByRole("switch", {
            name: "Build a reusable evaluation environment",
        })
        .click();
    await page
        .getByRole("combobox", { name: "Current model" })
        .selectOptions("current");
    const candidate = page.getByRole("combobox", { name: "Compare against" });
    await candidate.selectOptions("new");
    await expect
        .element(page.getByText("Try to improve the prompt"))
        .not.toBeInTheDocument();
    await page.getByRole("checkbox").click();
    await page.getByLabelText("Time per task (ms)").fill("0");
    await expect.element(button("Save and build evals")).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(0);
    await page.getByLabelText("Time per task (ms)").fill("1500");
    await button("Save and build evals").click();
    await expect.element(button("Review benchmark")).toBeEnabled();
    await expect.element(page.getByText(/current vs new/)).toBeVisible();
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(3);
    expect(JSON.parse(String(writes[1].options.body)).benchmark).toEqual({
        split: "dev",
        protocol: "direct_answer",
        models: ["current", "new"],
        max_requests: 10,
        max_cases: 5,
        task_deadline_ms: 1500,
    });
});

it("can restore individual exclusions and undo a repair without a network call", async () => {
    const { h } = show();
    await pick();
    await button("Exclude row 2").click();
    await page.getByText("Why rows were excluded").click();
    await page
        .getByLabelText("Filter excluded rows")
        .selectOptions("Excluded by you");
    await button("Restore row 2").click();
    await expect.element(page.getByText("60 ready")).toBeVisible();
    await button("Edit row 2").click();
    await button("Apply and recheck").click();
    await button("Undo edit to row 2").click();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("suggests SFT on sparse feedback and switches to RLHF only for confirmed pairs", async () => {
    const { h } = show();
    h.studio.managed.catalog!.auto_recipe = true;
    const csv =
        "id,question,answer,rejected\n" +
        Array.from({ length: 9 }, (_, i) =>
            [i, "Order " + i, "yes", i < 3 ? "no" : ""].join(","),
        ).join("\n");
    await page.getByLabelText(/CSV, TSV/).upload(new File([csv], "mixed.csv"));
    await expect
        .element(page.getByText(/Auto · Supervised LoRA/))
        .toBeVisible();
    await expect.element(page.getByText("9 ready")).toBeVisible();
    await page
        .getByLabelText("Rejected answer · optional")
        .selectOptions("rejected");
    await expect.element(page.getByText("3 ready")).toBeVisible();
    await expect
        .element(page.getByText(/Auto · Preference LoRA/))
        .toBeVisible();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Reviewed feedback");
    await page
        .getByRole("switch", { name: "A human reviewed each pair for RLHF" })
        .click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    expect(JSON.parse(String(writesOf(h.calls)[2].options.body))).toMatchObject(
        {
            method: "auto",
            model: "reward-base",
            feedback_origin: "human",
            feedback_ref: "Reviewed feedback",
        },
    );
    await openSettings();
    await page.getByLabelText("Base model").selectOptions("other-scorer");
    await page
        .getByRole("checkbox", { name: /A human reviewed each preference/ })
        .click();
    await expect.element(button("Start training")).toBeEnabled();
    expect(
        JSON.parse(String(writesOf(h.calls).at(-1)?.options.body)),
    ).toMatchObject({
        method: "auto",
        model: "preference",
    });
});

it("cancels and replaces ERP imports without applying late worker messages", async () => {
    const workers: TestWorker[] = [];
    class TestWorker {
        onmessage?: (event: MessageEvent) => void;
        postMessage = vi.fn();
        terminate = vi.fn();
        constructor() {
            workers.push(this);
        }
        send(data: unknown) {
            this.onmessage?.(new MessageEvent("message", { data }));
        }
    }
    vi.stubGlobal("Worker", TestWorker);
    const { h } = show();
    const choose = page.getByLabelText(/CSV, TSV/);
    const zip = new File(["archive"], "erp.zip");
    await choose.upload(zip);
    const bar = page.getByRole("progressbar", { name: "ERP-Bench import" });
    await expect.element(bar).toBeVisible();
    workers[0].send({ progress: { done: 45, total: 300 } });
    await expect.element(bar).toHaveAttribute("value", "45");
    await page.getByRole("button", { name: "Cancel import" }).click();
    expect(workers[0].terminate).toHaveBeenCalledOnce();
    await choose.upload(zip);
    await page.getByLabelText("Replacement ZIP or data file").upload(zip);
    expect(workers[1].terminate).toHaveBeenCalledOnce();
    workers[0].send({ error: "Stale archive" });
    workers[1].send({ progress: { done: 200, total: 300 } });
    await expect.element(bar).not.toHaveAttribute("value");
    workers[2].send({ progress: { done: 5, total: 20 } });
    await expect.element(bar).toHaveAttribute("value", "5");
    h.studio.epoch++;
    await expect.poll(() => workers[2].terminate.mock.calls.length).toBe(1);
    workers[2].send({ error: "Stale workspace" });
    await expect.element(bar).not.toBeInTheDocument();
    await expect
        .element(page.getByText(/Stale archive|Stale workspace/))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("recovers from an invalid ZIP in the worker and permits a new selection", async () => {
    const { h } = show();
    const choose = page.getByLabelText(/CSV, TSV/);
    await choose.upload(new File(["invalid"], "bad.zip"));
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Cannot read this ZIP");
    await expect.element(choose).toBeEnabled();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("recognizes a Harbor component, then reviews an ERP folder locally and clears approval on task change", async () => {
    const { h } = show();
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(new File(["{}"], "scenario_data.json"));
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("complete ERP-Bench folder");
    const files = [1, 2, 3].flatMap((id) => {
        const instruction = "- Demo: 3 units due in 2 days";
        return Object.entries({
            "task.toml": 'schema_version = "1.1"',
            "instruction.md": instruction,
            "environment/scenario_data.json": JSON.stringify({
                instruction,
                scenario_number: id,
                customers: [
                    {
                        name: "Demo",
                        ref: "demo",
                        email: "private@example.invalid",
                    },
                ],
            }),
            "solution/optimal_plan.json": JSON.stringify({
                allocations: [
                    {
                        ref: "demo",
                        demand: 3,
                        deadline: 2,
                        stock_allocated: 1,
                        purchase_units: 2,
                        assembly_units: 0,
                        fulfilled_demand: 3,
                    },
                ],
            }),
        }).map(([name, content]) =>
            Object.defineProperty(
                new File([content], name),
                "webkitRelativePath",
                { value: "archive/" + id + "_easy_pattern_" + id + "/" + name },
            ),
        );
    });
    const input = page.getByLabelText("Choose ERP-Bench folder").element();
    Object.defineProperty(input, "files", { value: files });
    input.dispatchEvent(new Event("change", { bubbles: true }));
    await expect.element(page.getByText("3 ready")).toBeVisible();
    await expect.element(page.getByText(/3 rows · Company data/)).toBeVisible();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Policy");
    const consent = page.getByRole("checkbox");
    await consent.click();
    await expect.element(button("Save and check evals")).toBeEnabled();
    await page.getByRole("radio", { name: /Audit a plan/ }).click();
    await expect.element(consent).not.toBeChecked();
    await expect.element(button("Save and check evals")).toBeDisabled();
    await page.getByLabelText("Find a task").selectOptions("2");
    await expect.element(page.getByText(/Order brief 3/)).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("clears the previous selection before approving a changed shipment decision", async () => {
    const { h } = show(true);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await openTools();
    await button("Preview examples").click();
    const row = page.getByRole("checkbox", { name: "Use variant of row 2" });
    await row.click();
    await page
        .getByRole("combobox", { name: "Change", exact: true })
        .selectOptions("reservation-v1");
    await expect.element(page.getByText(/Reserved 11/)).toBeVisible();
    await expect.element(page.getByText("Proposed answer")).toBeVisible();
    await expect.element(page.getByText(/ship →/)).toBeVisible();
    await expect.element(button("Approve 0 for training")).toBeDisabled();
    await row.click();
    await button("Approve 1 for training").click();
    await expect.element(button("Start training")).toBeEnabled();
    const mutations = writesOf(h.calls).filter((p) =>
        p.path.endsWith("/training-variants"),
    );
    expect(mutations).toHaveLength(1);
    expect(JSON.parse(String(mutations[0].options.body))).toMatchObject({
        recipe: "reservation-v1",
        selected: ["e".repeat(64)],
    });
});

it("shows the plan at capacity and requires a separate start after rechecking", async () => {
    const plan = budgetReview(32, 32).workflow;
    const { h, detail } = show(false, false, false, false, undefined, plan);
    const prior = managedRun("stopped");
    prior.workflow = {
        ...plan,
        stages: { ...plan.stages, evaluation: "old", deployment: "old" },
    };
    const matching = { ...servableRun(), id: "f".repeat(32), workflow: plan };
    h.studio.managed.items = [prior, matching];
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect
        .element(
            page.getByText(
                "Compute needs $2.37. $0.41 is available. Nothing reserved.",
            ),
        )
        .toBeVisible();
    await expect.element(button("Start training")).not.toBeInTheDocument();
    await openSettings();
    await page.getByText("Run plan · $2.69 limit").click();
    await expect
        .element(page.getByText("$1.17", { exact: true }))
        .toBeVisible();
    await page.getByLabelText("Compare settings").selectOptions(prior.id);
    await expect
        .element(page.getByText("Changed · Evaluation, Serving"))
        .toBeVisible();
    await expect
        .element(page.getByText(/Starting this run trains again/))
        .toBeVisible();
    await expect.element(button("Review saved model")).not.toBeInTheDocument();
    await page.getByLabelText("Compare settings").selectOptions(matching.id);
    await expect.element(button("Review saved model")).toBeEnabled();
    await button("Recheck availability").click();
    await expect.element(button("Start training")).toBeEnabled();
    expect(
        writesOf(h.calls).filter((c) => c.path === "/v1/managed-runs"),
    ).toHaveLength(0);
    await button("Start training").click();
    await vi.waitFor(() => expect(detail).toHaveBeenCalledOnce());
    const submitted = writesOf(h.calls).filter(
        (c) => c.path === "/v1/managed-runs",
    );
    expect(submitted).toHaveLength(1);
    expect(
        new Headers(submitted[0].options.headers).get(
            "X-Faraday-Workflow-SHA256",
        ),
    ).toBe(plan.version_sha256);
});

it("lets a model suggest unfamiliar fields from counts and checks the projection before upload", async () => {
    const { h } = show();
    h.studio.endpoints = [
        endpoint(
            "field-planner",
            {},
            {
                enabled: true,
                digest: "c".repeat(64),
                budget: {
                    can_dispatch: true,
                    digest: "b".repeat(64),
                    config: { reserve_per_request_usd: "0.01" },
                },
            },
        ),
    ];
    vi.spyOn(h.studio, "refreshWorkspace").mockResolvedValue(undefined);
    const original = h.route!;
    h.route = async (url, options) => {
        if (url === "/v1/data/column-plan") {
            const sent = JSON.parse(String(options.body));
            return h.response(200, {
                request_id: sent.request_id,
                model_requests: 1,
                mapping: {
                    group: "Lot",
                    prompt: "Product",
                    answer: "Disposition",
                },
                extras: ["OnHand", "Demand"],
            });
        }
        return original(url, options);
    };
    const file = [
        "Lot,Product,OnHand,Demand,Disposition,password",
        "5681,private-widget,60,58,ship,private-canary",
        "5682,private-mount,70,78,hold,private-canary",
        "5683,private-panel,80,80,ship,private-canary",
        "5683,private-panel,80,80,ship,private-canary",
    ].join("\n");
    await page.getByLabelText(/CSV, TSV/).upload(new File([file], "raw.csv"));
    await page.getByText("Suggest columns with a model").click();
    await page
        .getByLabelText("Column suggestion model")
        .selectOptions("field-planner");
    expect(writesOf(h.calls)).toHaveLength(0);
    await button("Suggest fields · 1 request").click();
    await expect.element(page.getByText(/3 usable · 1 excluded/)).toBeVisible();
    const requests = writesOf(h.calls);
    expect(requests).toHaveLength(1);
    expect(requests[0].path).toBe("/v1/data/column-plan");
    const serialized = String(requests[0].options.body);
    expect(serialized).not.toMatch(/private|ship|hold|5681|raw.csv|password/);
    expect(JSON.parse(serialized)).toMatchObject({
        approve_one_request: true,
        columns: [
            { name: "Lot", present: 4, distinct: 3 },
            { name: "Product" },
            { name: "OnHand" },
            { name: "Demand" },
            { name: "Disposition" },
        ],
    });
    await button("Use suggested fields").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(1);
    await expect.element(button("Save and check evals")).toBeDisabled();
});

it("re-quotes a single L4 and shorter stages without switching or starting on its own", async () => {
    const { h } = show(true);
    const catalog = h.studio.managed.catalog!;
    const l4 = "ml.g6.xlarge",
        other = "ml.g5.xlarge";
    const rates = {
        training: { [l4]: "1.2", [other]: "1.5" },
        serving: { [l4]: "1.2", [other]: "1.5" },
        pinned_training_hourly_usd: { [l4]: "1.2" },
    };
    catalog.compute_rate = {
        hourly_usd: "1.515",
        cleanup_seconds: 1800,
        run_overhead_usd: "0.1",
        instance_types: [l4, other],
        gpu_rates: rates,
    };
    catalog.minimum_text_compute_usd = "1.665500";
    catalog.pinned_text_minimum = {
        instance_type: l4,
        minimum_text_compute_usd: "1.340000",
        minimum_text_budget_blocks: [],
    };
    catalog.compute_allowance = {
        ...catalog.compute_allowance!,
        available_usd: "1.540000",
    };
    const reviews: Record<string, unknown>[] = [];
    const route = h.route;
    h.route = async (path, options) => {
        const response = await route(path, options);
        if (!path.startsWith("/v1/managed-runs/prepare?")) return response;
        const req = JSON.parse(String(options.body));
        reviews.push(req);
        const quote = await response.json();
        const count = quote.request.serving_requests;
        const { workflow, inference_hold_usd } = budgetReview(count, count);
        const pinned = req.instance_type === l4;
        const seconds = req.stage_limit_seconds ?? 900;
        const fits = pinned && seconds === 360;
        const train = fits ? "0.820000" : pinned ? "1.000000" : "1.236250";
        const serve = fits ? "0.720000" : pinned ? "0.900000" : "1.136250";
        const compute = fits ? "1.540000" : pinned ? "1.900000" : "2.372500";
        workflow.limits_usd = {
            training: train,
            evaluation_and_serving: serve,
            requests: inference_hold_usd,
            combined: (Number(compute) + Number(inference_hold_usd)).toFixed(6),
        };
        const check = {
            reason: "compute",
            required_usd: compute,
            available_usd: "1.540000",
            shortfall_usd: pinned ? "0.360000" : "0.832500",
        };
        const stage = (training: boolean) => [
            {
                instance_type: l4,
                hourly_usd: "1.2",
                full_stage_usd: training
                    ? fits
                        ? "0.820000"
                        : "1.000000"
                    : fits
                      ? "0.720000"
                      : "0.900000",
            },
            ...(pinned
                ? []
                : [
                      {
                          instance_type: other,
                          hourly_usd: "1.5",
                          full_stage_usd: training ? "1.225000" : "1.125000",
                      },
                  ]),
        ];
        return h.response(200, {
            ...quote,
            workflow,
            inference_hold_usd,
            compute_hold_usd: compute,
            gpu_rates: rates,
            training_pricing: {
                training_seconds: seconds,
                serving_seconds: seconds,
                cleanup_seconds: 1800,
                overhead_usd: "0.1",
                training: stage(true),
                serving: stage(false),
                lowest_compute_usd: fits ? compute : "1.900000",
                highest_compute_usd: pinned ? compute : "2.350000",
            },
            ...(fits
                ? {}
                : {
                      launch_blocked: check,
                      launch_blockers: [check],
                      stage_budget: pinned
                          ? {
                                minimum_compute_usd: "1.340000",
                                minimum_shortfall_usd: "0.000000",
                                stage_limit_seconds: 360,
                                serving_requests: 0,
                                compute_hold_usd: "1.540000",
                                total_hold_usd: "1.540000",
                            }
                          : {
                                minimum_compute_usd: "1.665500",
                                minimum_shortfall_usd: "0.125500",
                            },
                  }),
        });
    };
    await button("Try feedback pairs").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    const start = button("Start training");
    await expect.element(button("Review L4 only")).toBeEnabled();
    await expect.element(start).not.toBeInTheDocument();
    expect(reviews).toHaveLength(1);
    await button("Review L4 only").click();
    await expect.element(button("Preview 6 min per stage")).toBeEnabled();
    expect(reviews[1]).toEqual({
        ...reviews[0],
        id: expect.any(String),
        instance_type: l4,
    });
    await expect.element(start).not.toBeInTheDocument();
    await button("Preview 6 min per stage").click();
    await expect.element(start).toBeEnabled();
    await expect
        .element(page.getByText("Maximum hold", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("L4 only (ml.g6.xlarge)"))
        .toBeVisible();
    await expect
        .element(page.getByText("6 min per stage · Save after evaluation"))
        .toBeVisible();
    expect(reviews[2]).toEqual({
        ...reviews[1],
        id: expect.any(String),
        stage_limit_seconds: 360,
        serving_requests: 0,
    });
    expect(
        writesOf(h.calls).filter((c) => c.path === "/v1/managed-runs"),
    ).toHaveLength(0);
    await start.click();
    const posts = writesOf(h.calls).filter(
        (c) => c.path === "/v1/managed-runs",
    );
    expect(posts).toHaveLength(1);
    expect(JSON.parse(String(posts[0].options.body))).toMatchObject({
        instance_type: l4,
        serving_seconds: 360,
        training_timeout_seconds: 360,
        serving_requests: 0,
    });
});

it.each([
    "fits",
    "changed",
    "minimum",
    "different price",
    "stale balance",
] as const)(
    "rechecks an affordable stage limit without dropping any held-out examples (%s)",
    async (scenario) => {
        const { h } = show(true);
        const catalog = h.studio.managed.catalog!;
        catalog.compute_rate = {
            ...catalog.compute_rate!,
            hourly_usd: "1.515",
            cleanup_seconds: 1800,
            run_overhead_usd: "0.1",
        };
        const route = h.route;
        const reviews: Record<string, unknown>[] = [];
        const gap = scenario === "minimum";
        h.route = async (path, options) => {
            const response = await route(path, options);
            if (
                path !==
                "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true"
            )
                return response;
            const req = JSON.parse(String(options.body));
            reviews.push(req);
            const quote = await response.json();
            const count = quote.request.serving_requests;
            const { workflow, inference_hold_usd } = budgetReview(count, count);
            const shorter = !!req.stage_limit_seconds;
            workflow.limits_usd = {
                training: shorter ? "1.009000" : "1.236250",
                evaluation_and_serving: shorter ? "0.909000" : "1.136250",
                requests: inference_hold_usd,
                combined: shorter
                    ? scenario === "different price"
                        ? "1.918001"
                        : "1.918000"
                    : "2.692500",
            };
            if (scenario === "changed" && shorter)
                workflow.stages.evaluation = "different";
            const check = {
                reason: "compute",
                required_usd: "2.372500",
                available_usd: gap
                    ? "1.145502"
                    : scenario === "stale balance"
                      ? "1.917999"
                      : "1.918000",
                shortfall_usd: gap ? "1.226998" : "0.454500",
            };
            return h.response(200, {
                ...quote,
                workflow,
                inference_hold_usd,
                compute_hold_usd: shorter ? "1.918000" : "2.372500",
                ...(shorter
                    ? {}
                    : {
                          launch_blocked: check,
                          launch_blockers: [check],
                          stage_budget: {
                              minimum_compute_usd: "1.665500",
                              minimum_shortfall_usd: gap
                                  ? "0.519998"
                                  : "0.000000",
                              ...(gap
                                  ? {}
                                  : {
                                        stage_limit_seconds: 360,
                                        serving_requests: 0,
                                        compute_hold_usd: "1.918000",
                                        total_hold_usd: "1.918000",
                                    }),
                          },
                      }),
            });
        };
        await button("Try feedback pairs").click();
        await page.getByRole("checkbox").click();
        await button("Save and check evals").click();
        const start = button("Start training");
        const shorter = button("Preview 6 min per stage");
        if (scenario === "stale balance") {
            await expect
                .element(page.getByText("Run blocked. Nothing reserved."))
                .toBeVisible();
            await expect.element(shorter).not.toBeInTheDocument();
            await expect.element(start).not.toBeInTheDocument();
            expect(reviews).toHaveLength(1);
            return;
        }
        if (gap) {
            await expect
                .element(page.getByText(/60 seconds per stage/))
                .toHaveTextContent("$0.519998 short");
            await expect.element(shorter).not.toBeInTheDocument();
            await expect.element(start).not.toBeInTheDocument();
            expect(reviews).toHaveLength(1);
            return;
        }
        await expect.element(shorter).toBeEnabled();
        await expect.element(start).not.toBeInTheDocument();
        await shorter.click();
        await expect.poll(() => reviews.length).toBe(2);
        expect(reviews[1]).toEqual({
            ...reviews[0],
            id: expect.any(String),
            stage_limit_seconds: 360,
            serving_requests: 0,
        });
        expect(reviews[1].id).not.toBe(reviews[0].id);
        expect(
            writesOf(h.calls).some((c) => c.path === "/v1/managed-runs"),
        ).toBe(false);
        if (scenario === "changed" || scenario === "different price") {
            await expect
                .element(page.getByText(/Settings changed/))
                .toBeVisible();
            await expect.element(start).not.toBeInTheDocument();
            return;
        }
        await expect
            .element(page.getByLabelText("Time limit per stage"))
            .toHaveValue("360");
        await expect
            .element(page.getByLabelText("After evaluation"))
            .toHaveValue("0");
        await start.click();
        const posts = writesOf(h.calls);
        expect(
            posts.filter((c) => c.path === "/v1/data/reviewed-uploads"),
        ).toHaveLength(1);
        expect(
            posts.filter((c) => c.path.endsWith("/eval-check")),
        ).toHaveLength(1);
        expect(posts.at(-1)?.path).toBe("/v1/managed-runs");
        expect(JSON.parse(String(posts.at(-1)?.options.body))).toMatchObject({
            id: reviews[1].id,
            training_timeout_seconds: 360,
            serving_seconds: 360,
            serving_requests: 0,
        });
    },
);

it.each(["found", "check", "retry"] as const)(
    "recovers an interrupted training start inside the upload (%s)",
    async (mode) => {
        const { h, close, detail } = show(true);
        const route = h.route;
        const path = "/v1/managed-runs";
        const workflow = budgetReview(32, 32).workflow;
        let id = "";
        let checks = 0;
        let attempts = 0;
        const recorded = () =>
            h.response(200, {
                ...managedRun("queued"),
                id: id.replaceAll("-", ""),
            });
        h.route = async (url, options) => {
            if (url === path && options.method === "POST") {
                attempts++;
                if (attempts > 1) return recorded();
                id = JSON.parse(String(options.body)).id;
                throw new Error("lost start response");
            }
            if (id && url === path + "/" + id) {
                checks++;
                return mode === "found" || checks > 1
                    ? recorded()
                    : h.response(404, { detail: "not yet" });
            }
            const reply = await route(url, options);
            if (
                url ===
                path +
                    "/prepare?include_blocked=true&include_capacity_retry=true"
            )
                return h.response(200, { ...(await reply.json()), workflow });
            return reply;
        };
        await button("Try a messy sample").click();
        await page.getByRole("checkbox").click();
        await button("Save and check evals").click();
        await button("Start training").click();
        expect(id).not.toBe("");
        await expect.poll(() => checks).toBe(1);
        if (mode !== "found") {
            await expect
                .element(page.getByText(id, { exact: true }))
                .toBeVisible();
            await expect
                .element(page.getByText(/Approved limit/))
                .toHaveTextContent("qwen · Approved limit $2.69");
            await expect.element(button("Check status")).toBeEnabled();
            await expect.element(button("Retry same request")).toBeEnabled();
            const clipboard = vi.fn().mockResolvedValue(undefined);
            vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
            await button("Copy run ID").click();
            expect(clipboard).toHaveBeenCalledExactlyOnceWith(id);
            expect(attempts).toBe(1);
            expect(checks).toBe(1);
            expect(detail).not.toHaveBeenCalled();
            expect(close).not.toHaveBeenCalled();
            expect(attempts).toBe(1);
            await button(
                mode === "check" ? "Check status" : "Retry same request",
            ).click();
        }
        await expect.poll(() => close.mock.calls.length).toBe(1);
        expect(detail).toHaveBeenCalledExactlyOnceWith(
            expect.objectContaining({
                view: "managed-run",
                params: { id: id.replaceAll("-", "") },
            }),
        );
        expect(h.studio.managed.pending).toBeNull();
        expect(checks).toBe(mode === "check" ? 2 : 1);
        const posts = writesOf(h.calls);
        expect(
            posts.filter((x) => x.path === "/v1/data/reviewed-uploads"),
        ).toHaveLength(1);
        expect(
            posts.filter((x) => x.path.endsWith("/eval-check")),
        ).toHaveLength(1);
        expect(
            posts.filter(
                (x) =>
                    x.path ===
                    path +
                        "/prepare?include_blocked=true&include_capacity_retry=true",
            ),
        ).toHaveLength(1);
        const starts = posts.filter((x) => x.path === path);
        expect(starts).toHaveLength(mode === "retry" ? 2 : 1);
        for (const start of starts) {
            expect(start.options.body).toBe(starts[0].options.body);
            const headers = new Headers(start.options.headers);
            expect(headers.get("X-Faraday-Profile-SHA256")).toBe(
                "c".repeat(64),
            );
            expect(headers.get("X-Faraday-Workflow-SHA256")).toBe(
                workflow.version_sha256,
            );
        }
    },
);

async function chooseUnranked(count = 5) {
    const csv = [
        "prompt,group,reply_a,reply_b",
        ...Array.from({ length: count }, (_, i) =>
            ["Check " + i, "g" + i, "reply " + i, "alternative " + i].join(","),
        ),
    ].join("\n");
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(new File([csv], "replies.csv"));
}

it("pins the reviewed AWS upload and quotes both replies for DPO without starting training", async () => {
    const { h } = show();
    const catalog = h.studio.managed.catalog!;
    Object.assign(catalog, {
        customer_compute: {
            owner: "customer",
            workspace: "home",
            provider: "aws",
            reference_suffix: "1234",
        },
        reviewed_dpo: true,
        customer_uploads: true,
        customer_preferences: true,
        customer_sft_only: false,
        auto_recipe: true,
        training_options: catalog.training_options!.filter(
            (o) => o.method !== "reward",
        ),
    });
    const rows = Array.from({ length: 8 }, (_, i) => [
        String(i),
        "Check item " + i,
        "I can check shipping.",
        "It arrives today.",
    ]);
    const csv = [
        "group,prompt,answer,rejected",
        ...rows.map((row) => row.join(",")),
    ].join("\n");
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(new File([csv], "reviewed.csv"));
    await expect
        .element(page.getByText(/Auto · Preference LoRA/))
        .toBeVisible();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Reviewed pairs");
    await page.getByRole("checkbox", { name: /I reviewed/ }).click();
    expect(writesOf(h.calls)).toHaveLength(0);
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const posts = writesOf(h.calls);
    expect(posts.map((p) => p.path)).toEqual([
        "/v1/data/reviewed-uploads",
        "/v1/data/datasets/" + "d".repeat(64) + "/eval-check",
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
    ]);
    expect(
        new Headers(posts[0].options.headers).get("X-Faraday-Profile-SHA256"),
    ).toBe(catalog.compute!.profile_sha256);
    const saved = JSON.parse(String(posts[0].options.body));
    expect(saved).toMatchObject({
        project: "orders",
        evidence_kind: "customer",
    });
    expect(
        saved.rows.map(
            (r: { prompt: string; answer: string; rejected: string }) => [
                r.prompt,
                r.answer,
                r.rejected,
            ],
        ),
    ).toEqual(rows.map((row) => row.slice(1)));
    expect(JSON.parse(String(posts[2].options.body))).toMatchObject({
        model: "preference",
        method: "auto",
        dataset: "d".repeat(64),
    });
});

it("keeps unranked responses local until explicit approval and never promotes ties or skips", async () => {
    const { h } = show();
    h.studio.managed.catalog!.auto_recipe = true;
    await chooseUnranked();
    await expect
        .element(page.getByText("Check 0", { exact: true }))
        .toBeVisible();
    await button("Both work").click();
    await button("Neither works").click();
    await button("Undo last choice").click();
    await expect
        .element(page.getByText("Check 1", { exact: true }))
        .toBeVisible();
    await button("Neither works").click();
    await button("Choose A").click();
    await button("Choose B").click();
    await button("Choose A").click();
    await button("Review 3 preference pairs").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    await expect
        .element(page.getByText(/Auto · Preference LoRA/))
        .toBeVisible();
    await expect
        .element(
            page.getByRole("switch", {
                name: "A human reviewed each pair for RLHF",
            }),
        )
        .not.toBeChecked();
    expect(writesOf(h.calls)).toHaveLength(0);
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Reviewed pairs");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const data = JSON.parse(String(writesOf(h.calls)[0].options.body));
    expect(data.evidence_kind).toBe("customer");
    expect(data.rows.map((r: { prompt: string }) => r.prompt)).toEqual([
        "Check 2",
        "Check 3",
        "Check 4",
    ]);
    for (const [i, row] of data.rows.entries()) {
        expect(row.group).toMatch(/^[0-9a-f]{64}$/);
        expect([row.answer, row.rejected].sort()).toEqual([
            "alternative " + (i + 2),
            "reply " + (i + 2),
        ]);
    }
    expect(JSON.stringify(data)).not.toMatch(/Check [01]|reply_a|reply_b/);
});

it("writes missing answers locally, allows corrections and preserves approval gates", async () => {
    const { h } = show(true);
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(
            new File(
                [
                    "ticket_id,request\n11,Delivery window\n12,Reschedule\n13,Cancelled",
                ],
                "tickets.csv",
            ),
        );
    const editor = page.getByLabelText("Your answer");
    await editor.fill("try@example.org");
    await expect.element(button("Use answer")).toBeDisabled();
    for (const reply of [
        "Between two and four",
        "Let's find a date",
        "I will confirm",
    ]) {
        await editor.fill(reply);
        await button("Use answer").click();
    }
    await button("Undo last choice").click();
    await expect.element(editor).toHaveValue("I will confirm");
    await editor.fill("I will confirm today");
    await button("Use answer").click();
    await button("Review 3 answers").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    await expect.element(page.getByRole("checkbox")).toBeDisabled();
    await expect
        .element(
            page.getByText(/This workspace is limited to synthetic examples/),
        )
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("lets an SFT-only workspace stop early and sends no rejected or unreviewed text", async () => {
    const { h } = show();
    h.studio.managed.catalog!.customer_sft_only = true;
    await chooseUnranked(7);
    await button("Choose A").click();
    await button("Choose B").click();
    await button("Write my own").click();
    await page
        .getByLabelText("Your answer")
        .fill("Check directly with dispatch");
    await button("Use answer").click();
    await button("Review so far").click();
    await expect.element(page.getByText(/4 unreviewed/)).toBeVisible();
    await expect
        .element(button("Review 2 preference pairs"))
        .not.toBeInTheDocument();
    await button("Continue reviewing").click();
    await expect
        .element(page.getByText("Check 3", { exact: true }))
        .toBeVisible();
    await button("Review so far").click();
    await button("Review 3 answers").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Reviewed answers");
    await page.getByRole("checkbox").click();
    expect(writesOf(h.calls)).toHaveLength(0);
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const data = JSON.parse(String(writesOf(h.calls)[0].options.body));
    expect(data.rows).toHaveLength(3);
    expect(data.rows[2]).toMatchObject({
        prompt: "Check 2",
        answer: "Check directly with dispatch",
    });
    expect(JSON.stringify(data)).not.toMatch(
        /rejected|Check [3-6]|reply 2|alternative 2/,
    );
});

it("handles unranked replies next to requests that need a written answer", async () => {
    const { h } = show();
    const source = [
        { prompt: "Check the status", group: "order-1" },
        {
            prompt: "Reschedule",
            group: "order-2",
            reply_a: "Which day?",
            reply_b: "No.",
        },
        { prompt: "Wrong invoice", group: "order-3" },
    ];
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(new File([JSON.stringify(source)], "mixed.json"));
    await button("Map columns").click();
    await expect.element(page.getByText(/1 pair · 2 unanswered/)).toBeVisible();
    await button("Start review").click();
    await expect
        .element(page.getByText("Check the status", { exact: true }))
        .toBeVisible();
    await page.getByLabelText("Your answer").fill("I will check now.");
    await button("Use answer").click();
    await button("Choose B").click();
    await page.getByLabelText("Your answer").fill("Please wait while I check.");
    await button("Use answer").click();
    await expect.element(button("Review 1 preference pair")).toBeDisabled();
    await button("Review 3 answers").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

function setupDraftModel(
    h: ReturnType<typeof show>["h"],
    onRequest?: (index: number) => Promise<boolean>,
) {
    const fixture = endpoint(
        "writer",
        {},
        {
            enabled: true,
            digest: "d".repeat(64),
            funded_requests: 3,
            budget: {
                can_dispatch: true,
                digest: "b".repeat(64),
                available_usd: "2",
                config: { name: "support", reserve_per_request_usd: "0.0015" },
            },
        },
    );
    h.studio.endpoints = [fixture];
    vi.spyOn(h.studio, "refreshWorkspace").mockResolvedValue(undefined);
    const route = h.route!;
    const received: string[] = [];
    h.route = async (url, optionsForRequest) => {
        if (url !== "/v1/data/reply-drafts")
            return route(url, optionsForRequest);
        const payload = JSON.parse(String(optionsForRequest.body));
        received.push(payload.prompt);
        if (onRequest && !(await onRequest(received.length)))
            return h.response(422, { detail: "bad-reply-canary" });
        return h.response(200, {
            request_id: payload.request_id,
            model_requests: 1,
            model: payload.model,
            replies: ["First " + payload.prompt, "Second " + payload.prompt],
        });
    };
    return { received };
}

async function drafting(
    options: {
        context?: "include" | "omit" | "match";
        synthetic?: boolean;
        onRequest?: (index: number) => Promise<boolean>;
    } = {},
) {
    const { h } = show(options.synthetic);
    h.studio.managed.catalog!.auto_recipe = true;
    const { received } = setupDraftModel(h, options.onRequest);
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(
            new File(
                [
                    options.context && options.context !== "match"
                        ? "group,prompt,context\nprivate1,Alpha,Ships today\nprivate2,Beta,On hold\nprivate3,Gamma,Already paid\nprivate4,Delta,Never share"
                        : "group,prompt\nprivate1,Alpha\nprivate2,Beta\nprivate3,Gamma\nprivate4,Delta",
                ],
                "messages.csv",
            ),
        );
    const open = button("Draft replies with a model");
    if (options.context === "match") {
        await button("Match a second file").click();
        await expect.element(open).not.toBeInTheDocument();
        await page
            .getByLabelText("Context file")
            .upload(
                new File(
                    [
                        "group,context,expected\nprivate3,Already paid,canary\nprivate2,On hold,hidden\nprivate1,Ships today,forbidden\nprivate4,Never share,other",
                    ],
                    "facts.csv",
                ),
            );
        await expect.element(page.getByText("Alpha Ships today")).toBeVisible();
        expect(document.body.innerText).not.toMatch(
            /private1|canary|forbidden/,
        );
        await button("Use matched context").click();
        await expect.element(button("Remove row context")).toBeVisible();
    } else if (options.context) {
        await expect.element(open).not.toBeInTheDocument();
        await expect.element(page.getByText("Alpha Ships today")).toBeVisible();
        await button("Next").click();
        await expect.element(page.getByText("Beta On hold")).toBeVisible();
        await button(
            options.context === "include"
                ? "Add row context"
                : "Use prompts only",
        ).click();
    }
    if (!options.synthetic) {
        await open.click();
        await page
            .getByLabelText("Draft with")
            .selectOptions(
                page.getByRole("option", { name: "writer · fixture" }),
            );
        await button("Select first 3").click();
        await expect
            .element(page.getByText(/\$0.0045 total hold/))
            .toBeVisible();
        await expect
            .element(page.getByRole("checkbox", { name: /Delta/ }))
            .toBeDisabled();
    }
    expect(writesOf(h.calls)).toHaveLength(0);
    return { h, received, open, send: button("Approve and send 3 requests") };
}

it.each(["include", "omit", "match"] as const)(
    "respects the local context decision (%s) in both drafting and saved examples",
    async (context) => {
        const { h, received, send } = await drafting({ context });
        const expected =
            context !== "omit"
                ? ["Alpha Ships today", "Beta On hold", "Gamma Already paid"]
                : ["Alpha", "Beta", "Gamma"];
        await send.click();
        await expect
            .element(page.getByText(/Drafts ready for 3 requests/))
            .toBeVisible();
        expect(received).toEqual(expected);
        await expect
            .element(button("Match a second file"))
            .not.toBeInTheDocument();
        await expect
            .element(button("Remove row context"))
            .not.toBeInTheDocument();
        await button("Choose A").click();
        await button("Choose B").click();
        await button("Choose A").click();
        await button("Review so far").click();
        await button("Review 3 answers").click();
        expect(writesOf(h.calls)).toHaveLength(3);
        await page.getByLabelText("Reviewer").fill("Reviewer");
        await page
            .getByLabelText("Approval reference")
            .fill("Reviewed replies");
        await page.getByRole("checkbox").click();
        await button("Save and check evals").click();
        await expect.element(button("Start training")).toBeEnabled();
        const upload = JSON.parse(String(writesOf(h.calls)[3].options.body));
        expect(upload.rows.map((r: { prompt: string }) => r.prompt)).toEqual(
            expected,
        );
        expect(JSON.stringify(upload)).not.toMatch(/private|Never share|Delta/);
    },
);

it("blocks a partial context column without losing manual reply entry or exposing sensitive cells", async () => {
    const { h } = show();
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(
            new File(
                [
                    "prompt,group,context\nChange date,a,Tomorrow\nOther,b,email@example.org",
                ],
                "rows.csv",
            ),
        );
    await expect
        .element(page.getByText(/Context omitted. Check row 3/))
        .toBeVisible();
    await expect.element(button("Add row context")).not.toBeInTheDocument();
    expect(document.body.innerText).not.toMatch(/email@example|Tomorrow/);
    await button("Use prompts only").click();
    await expect.element(page.getByLabelText("Your answer")).toBeVisible();
    await expect
        .element(page.getByText("Change date", { exact: true }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("drafts only approved prompts and keeps the rank and upload approvals separate", async () => {
    const { h, received, send } = await drafting();
    await send.click();
    await expect
        .element(page.getByText(/Drafts ready for 3 requests/))
        .toBeVisible();
    expect(received).toEqual(["Alpha", "Beta", "Gamma"]);
    const calls = writesOf(h.calls);
    expect(calls).toHaveLength(3);
    const ids = new Set();
    for (const call of calls) {
        const body = JSON.parse(String(call.options.body));
        expect(body).toEqual({
            model: "writer",
            request_id: expect.any(String),
            endpoint_digest: "d".repeat(64),
            budget_digest: "b".repeat(64),
            prompt: expect.any(String),
            approve_one_request: true,
        });
        expect(
            new Headers(call.options.headers).get("X-Faraday-Profile-SHA256"),
        ).toBe("c".repeat(64));
        ids.add(body.request_id);
    }
    expect(ids.size).toEqual(3);
    await button("Choose A").click();
    await button("Choose B").click();
    await button("Choose A").click();
    await button("Review so far").click();
    await button("Review 3 preference pairs").click();
    await expect
        .element(page.getByText(/A model helped draft 3 of 3/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(3);
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Reviewed drafts");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const upload = JSON.parse(String(writesOf(h.calls)[3].options.body));
    expect(upload.rows).toHaveLength(3);
    for (const row of upload.rows) {
        expect(row.model_assisted).toBe(true);
        expect([row.answer, row.rejected].sort()).toEqual([
            "First " + row.prompt,
            "Second " + row.prompt,
        ]);
    }
    expect(JSON.stringify(upload)).not.toMatch(/private|Delta/);
});

it("keeps successes on a failed draft and lets the reviewer edit without a preference", async () => {
    const { h, received, send } = await drafting({
        onRequest: async (i) => i !== 2,
    });
    await send.click();
    await expect
        .element(page.getByText(/Check usage before retrying/))
        .toBeVisible();
    expect(received).toEqual(["Alpha", "Beta"]);
    await button("Edit A").click();
    const input = page.getByLabelText("Your answer");
    expect((input.element() as HTMLTextAreaElement).value).toContain("Alpha");
    await input.fill("Edited");
    await button("Use answer").click();
    for (const reply of ["Reviewed beta", "Reviewed gamma"]) {
        await input.fill(reply);
        await button("Use answer").click();
    }
    await button("Review so far").click();
    await expect.element(button("Review 0 preference pairs")).toBeDisabled();
    await button("Review 3 answers").click();
    await expect
        .element(page.getByText(/A model helped draft 1 of 3/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(2);
});

it.each(["stop", "session", "budget"] as const)(
    "stops drafting on %s without retrying",
    async (mode) => {
        let resume!: () => void;
        const wait = new Promise<void>((r) => (resume = r));
        const { h, received, send } = await drafting({
            onRequest: async () => {
                await wait;
                return true;
            },
        });
        await send.click();
        await vi.waitFor(() => expect(received).toHaveLength(1));
        if (mode === "stop") await button("Stop after this request").click();
        if (mode === "session") h.studio.epoch++;
        if (mode === "budget") h.studio.endpoints = [];
        resume();
        if (mode === "session") {
            await expect
                .element(page.getByText(/Drafting replies for request/))
                .not.toBeInTheDocument();
            await expect.element(button("Choose A")).not.toBeInTheDocument();
        } else {
            await expect
                .element(page.getByText(/Drafts ready for 1 request/))
                .toBeVisible();
        }
        expect(received).toEqual(["Alpha"]);
        expect(writesOf(h.calls)).toHaveLength(1);
    },
);

it("leaves drafting unavailable for personal uploads on synthetic-only targets", async () => {
    const { open } = await drafting({ synthetic: true });
    await expect.element(open).not.toBeInTheDocument();
    await expect.element(page.getByLabelText("Your answer")).toBeVisible();
});

it("corrects or discards a mismatched export before any reply or model request", async () => {
    const { h } = show();
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(
            new File(
                ["order_id,prompt\n002,First\n003,Second"],
                "requests.csv",
            ),
        );
    await button("Match a second file").click();
    const file = page.getByLabelText("Context file");
    await file.upload(
        new File(["order_id,context\n003,Other\n002,Pickup"], "context.csv"),
    );
    await expect.element(page.getByText("First Pickup")).toBeVisible();
    await button("Next").click();
    await expect.element(page.getByText("Second Other")).toBeVisible();
    await file.upload(new File(["order_id,context\n003,hidden"], "bad.csv"));
    await expect
        .element(page.getByText(/No match for request row 2/))
        .toBeVisible();
    expect(document.body.innerText).not.toMatch(/Other|hidden|Pickup/);
    await expect.element(button("Use matched context")).not.toBeInTheDocument();
    await button("Back to requests").click();
    await expect
        .element(page.getByText("First", { exact: true }))
        .toBeVisible();
    await button("Match a second file").click();
    await file.upload(
        new File(["order_id,context\n003,Other\n002,Pickup"], "context.csv"),
    );
    await button("Use matched context").click();
    await button("Remove row context").click();
    await expect
        .element(page.getByText("First", { exact: true }))
        .toBeVisible();
    await page.getByLabelText("Your answer").fill("Keep this answer");
    await expect.element(button("Match a second file")).not.toBeInTheDocument();
    await button("Use answer").click();
    await expect.element(button("Match a second file")).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("starts independent questions only after the reviewer confirms and keeps a training approval separate", async () => {
    const { h } = show();
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(
            new File(['prompt\n"First, please"\nSecond\nThird'], "inbox.csv"),
        );
    await expect.element(page.getByText("First, please")).toBeVisible();
    await expect
        .element(page.getByLabelText("Your answer"))
        .not.toBeInTheDocument();
    await button("Use independent questions").click();
    for (const answer of ["Yes", "No", "Maybe"]) {
        await page.getByLabelText("Your answer").fill(answer);
        await button("Use answer").click();
    }
    await button("Review 3 answers").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    await expect.element(page.getByRole("checkbox")).not.toBeChecked();
    expect(writesOf(h.calls)).toHaveLength(0);
    await page.getByLabelText("Reviewer").fill("Ops");
    await page.getByLabelText("Approval reference").fill("Approved for test");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const saved = JSON.parse(String(writesOf(h.calls)[0].options.body));
    expect(saved.evidence_kind).toBe("customer");
    expect(saved.rows.map((r: { prompt: string }) => r.prompt)).toEqual([
        "First, please",
        "Second",
        "Third",
    ]);
    expect(
        new Set(saved.rows.map((r: { group: string }) => r.group)).size,
    ).toBe(3);
    expect(
        saved.rows.every((r: { group: string }) =>
            /^[0-9a-f]{64}$/.test(r.group),
        ),
    ).toBe(true);
});

it("maps an unanswered export, previews only selected facts and lets the reviewer go back before drafting", async () => {
    const { h } = show();
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(
            new File(
                [
                    "Case ref,Inbound,Facts,Internal,api_key\n" +
                        "007,First,Closed,never use,secret value\n" +
                        "008,Second,Pending,never use,another value\n" +
                        "009,Third,Ready,never use,hidden\n" +
                        "010,email@example.com,Draft,never use,last",
                ],
                "support.csv",
            ),
        );
    await expect.element(button("Create answers")).toBeDisabled();
    await page.getByLabelText("Primary input").selectOptions("Inbound");
    await page.getByLabelText("Group by").selectOptions("Case ref");
    await expect
        .element(page.getByText("First", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText(/1 excluded/)).toBeVisible();
    await page.getByLabelText("Supporting facts").selectOptions("Facts");
    await expect
        .element(page.getByText("First Closed", { exact: true }))
        .toBeVisible();
    await button("Next").click();
    await expect
        .element(page.getByText("Second Pending", { exact: true }))
        .toBeVisible();
    await button("Create answers").click();
    await expect
        .element(page.getByText("First Closed", { exact: true }))
        .toBeVisible();
    await button("Map columns").click();
    await page.getByLabelText("Supporting facts").selectOptions("Facts");
    await button("Create answers").click();
    await expect.element(button("Match a second file")).not.toBeInTheDocument();
    for (const answer of ["Fine", "No", "Yes"]) {
        await page.getByLabelText("Your answer").fill(answer);
        await expect.element(button("Map columns")).not.toBeInTheDocument();
        await button("Use answer").click();
    }
    await button("Review 3 answers").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    await page.getByLabelText("Reviewer").fill("Ops");
    await page.getByLabelText("Approval reference").fill("Approved for test");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const saved = JSON.parse(String(writesOf(h.calls)[0].options.body));
    expect(saved.rows.map((r: { prompt: string }) => r.prompt)).toEqual([
        "First Closed",
        "Second Pending",
        "Third Ready",
    ]);
    expect(JSON.stringify(saved)).not.toMatch(
        /never use|secret value|example.com|another value|Case ref|Inbound|api_key/,
    );
});

it("warns before reviewing an export with too few independent questions", async () => {
    const { h } = show();
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(new File(["request\nStraße\nSTRASSE\nOther"], "input.csv"));
    await button("Use independent questions").click();
    await expect.element(page.getByLabelText("Your answer")).toBeVisible();
    await expect
        .element(
            page
                .getByRole("region", { name: "Create answers" })
                .getByRole("status"),
        )
        .toHaveTextContent("2 groups. Saving a dataset needs at least 3.");
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("lets a reviewer clear an inferred answer and change facts without retaining the last column or sending data", async () => {
    const { h } = show();
    await page
        .getByLabelText(/CSV, TSV/)
        .upload(
            new File(
                [
                    "prompt,case_id,status,Notes,Other\nA,101,open,Wed,red\nB,102,closed,Friday,blue\nC,103,open,Mon,green",
                ],
                "input.csv",
            ),
        );
    await expect.element(button("Create answers")).not.toBeInTheDocument();
    await page.getByLabelText("Approved answer").selectOptions("");
    await page.getByLabelText("Supporting facts").selectOptions("Notes");
    await expect
        .element(page.getByText("A Wed", { exact: true }))
        .toBeVisible();
    await page.getByLabelText("Primary input").selectOptions("Other");
    await expect.element(page.getByText("red", { exact: true })).toBeVisible();
    await button("Create answers").click();
    await expect.element(page.getByText("red", { exact: true })).toBeVisible();
    await expect.element(button("Match a second file")).toBeVisible();
    await expect
        .element(page.getByText("A Wed", { exact: true }))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps two-reply review available when stock is auto-selected", async () => {
    show();
    const raw = [
        "Case ID,Request,Stock,Status,Reply A,Reply B",
        "s1,Order 300,315,open,ship,hold",
        "s2,Order 310,310,closed,ship,hold",
        "s3,Order 330,300,closed,hold,ship",
    ].join("\n");
    await page.getByLabelText(/CSV, TSV/).upload(new File([raw], "orders.csv"));
    await expect
        .element(page.getByLabelText("First reply column"))
        .toHaveValue("Reply A");
    await expect
        .element(page.getByLabelText("Second reply column"))
        .toHaveValue("Reply B");
});

it("reviews two imported replies with row facts without promoting the status column", async () => {
    const { h } = show();
    const raw = [
        "Inbound,Case ref,Status,Facts,Baseline,Challenger,Internal notes,api_key",
        "When is it due?,C-01,open,Due tomorrow.,Tomorrow.,Today.,never send,canary",
        "Can I exchange?,C-02,closed,Exchanges allowed.,Yes.,No.,never send,canary",
        "Is it ready?,C-03,open,Still pending.,Not yet.,Yes.,never send,canary",
        "Does it fit?,C-04,open,Standard fit.,Sure.,private@example.org,never send,canary",
    ].join("\n");
    await page.getByLabelText(/CSV, TSV/).upload(new File([raw], "help.csv"));
    await expect
        .element(page.getByLabelText("Approved answer"))
        .toHaveValue("Status");
    await button("Review two replies").click();
    await expect.element(button("Start review")).toBeDisabled();
    await page.getByLabelText("Request column").selectOptions("Inbound");
    await page.getByLabelText("Group by").selectOptions("Case ref");
    await page.getByLabelText("First reply column").selectOptions("Baseline");
    await page
        .getByLabelText("Second reply column")
        .selectOptions("Challenger");
    await page.getByLabelText("Supporting facts").selectOptions("Facts");
    await expect
        .element(
            page.getByText("When is it due? Due tomorrow.", { exact: true }),
        )
        .toBeVisible();
    await expect.element(page.getByText(/1 excluded/)).toBeVisible();
    await button("Start review").click();
    const choices = ["Tomorrow.", "Yes.", "Not yet."];
    for (const expected of choices) {
        const reply = page.getByText(expected, { exact: true });
        await expect.element(reply).toBeVisible();
        const choice = reply.element().parentElement!.querySelector("button")!;
        choice.click();
    }
    await button("Review 3 preference pairs").click();
    await expect.element(page.getByText("3 ready")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    await page.getByLabelText("Reviewer").fill("Ops");
    await page.getByLabelText("Approval reference").fill("Approved for test");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const saved = JSON.parse(String(writesOf(h.calls)[0].options.body));
    expect(saved.rows.map((r: { answer: string }) => r.answer)).toEqual(
        choices,
    );
    expect(saved.rows.map((r: { rejected: string }) => r.rejected)).toEqual([
        "Today.",
        "No.",
        "Yes.",
    ]);
    expect(saved.rows.map((r: { prompt: string }) => r.prompt)).toEqual([
        "When is it due? Due tomorrow.",
        "Can I exchange? Exchanges allowed.",
        "Is it ready? Still pending.",
    ]);
    expect(JSON.stringify(saved)).not.toMatch(
        /C-0|open|closed|never send|canary|example.org|Standard fit|Challenger|Baseline/,
    );
});

it("keeps the selected facts on return and saves edits as assisted answers without inventing preferences", async () => {
    const { h } = show();
    const raw = [
        "prompt,group,reply_a,reply_b,context,Status",
        "Where?,a,East,West,Location unknown,Pending",
        "When?,b,Today,Tomorrow,Opening date requested,Open",
        "Which?,c,Red,Blue,Size confirmed,Open",
        "Can I?,d,Yes,Absolutely,Permission granted,Closed",
    ].join("\n");
    await page.getByLabelText(/CSV, TSV/).upload(new File([raw], "pairs.csv"));
    await expect
        .element(page.getByLabelText("First reply column"))
        .toHaveValue("reply_a");
    await expect
        .element(page.getByLabelText("Second reply column"))
        .toHaveValue("reply_b");
    await expect
        .element(page.getByLabelText("Supporting facts"))
        .toHaveValue("");
    await page.getByLabelText("Supporting facts").selectOptions("context");
    await button("Start review").click();
    await button("Map columns").click();
    await expect
        .element(page.getByLabelText("Supporting facts"))
        .toHaveValue("context");
    await button("Start review").click();
    await button("Edit A").click();
    await page.getByLabelText("Your answer").fill("Let me check the location.");
    await button("Use answer").click();
    await expect.element(button("Map columns")).not.toBeInTheDocument();
    await button("Choose B").click();
    await button("Choose A").click();
    await button("Both work").click();
    await expect.element(button("Review 2 preference pairs")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /model helped draft the reply pairs/ })
        .click();
    await button("Review 3 answers").click();
    await expect
        .element(page.getByText(/A model helped draft 3 of 3/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    await page.getByLabelText("Reviewer").fill("Ops");
    await page.getByLabelText("Approval reference").fill("Approved for test");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    const { rows } = JSON.parse(String(writesOf(h.calls)[0].options.body));
    expect(rows).toHaveLength(3);
    expect(rows[0]).toMatchObject({
        prompt: "Where? Location unknown",
        answer: "Let me check the location.",
    });
    for (const row of rows) {
        expect(row.model_assisted).toBe(true);
        expect(row).not.toHaveProperty("rejected");
    }
    expect(JSON.stringify(rows)).not.toMatch(
        /East|West|Permission granted|Pending|Closed/,
    );
});

it.each(["dpo", "reward"] as const)(
    "requires actual preferences for a %s draft with custom reply headings",
    async (method) => {
        const { h } = show(
            false,
            false,
            false,
            false,
            undefined,
            undefined,
            undefined,
            method,
        );
        const raw = [
            "request,Case ref,Left,Right",
            "Where?,a,East,West",
            "When?,b,Today,Tomorrow",
            "Which?,c,Red,Blue",
        ].join("\n");
        await page
            .getByLabelText(/CSV, TSV/)
            .upload(new File([raw], "pairs.csv"));
        await button("Review two replies").click();
        await page.getByLabelText("Request column").selectOptions("request");
        await page.getByLabelText("Group by").selectOptions("Case ref");
        await page.getByLabelText("First reply column").selectOptions("Left");
        await page.getByLabelText("Second reply column").selectOptions("Right");
        await button("Start review").click();
        await expect.element(button("Write my own")).not.toBeInTheDocument();
        await expect.element(button("Edit A")).not.toBeInTheDocument();
        await button("Choose A").click();
        await button("Choose B").click();
        await button("Both work").click();
        await expect
            .element(button("Review 2 preference pairs"))
            .toBeDisabled();
        await expect
            .element(button("Review 2 answers"))
            .not.toBeInTheDocument();
        await button("Undo last choice").click();
        await button("Choose A").click();
        await button("Review 3 preference pairs").click();
        await expect.element(page.getByLabelText("Reviewer")).toBeVisible();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

async function startFollowUps() {
    const { h } = show(true);
    await button("Try a messy sample").click();
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    await openTools();
    await button("Add follow-ups").click();
    await expect.element(button("Start training")).not.toBeInTheDocument();
    return h;
}
it("adds one reviewed custom follow-up to training and checks a new quote without sending the original file", async () => {
    const h = await startFollowUps();
    await page.getByLabelText("Situation").selectOptions("custom");
    await page.getByLabelText("New message").fill("Call me at me@example.net");
    await expect.element(button("Preview follow-ups")).toBeDisabled();
    await page
        .getByLabelText("New message")
        .fill("Our receiving desk closes at noon.");
    await page.getByLabelText("Max follow-ups").fill("1");
    expect(writesOf(h.calls)).toHaveLength(3);
    await button("Preview follow-ups").click();
    await expect
        .element(page.getByText(/Our receiving desk closes at noon/))
        .toBeVisible();
    await expect
        .element(button("Draft replies with a model"))
        .not.toBeInTheDocument();
    await page
        .getByLabelText("Your answer")
        .fill("I will check the delivery window.");
    await button("Use answer").click();
    await button("Review 1 answer").click();
    const save = button("Save training version");
    await expect.element(save).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /I reviewed these replies/ })
        .click();
    await button("Back to review").click();
    await button("Review 1 answer").click();
    await expect.element(save).toBeDisabled();
    expect(writesOf(h.calls)).toHaveLength(4);
    await page
        .getByRole("checkbox", { name: /I reviewed these replies/ })
        .click();
    await save.click();
    await expect.element(button("Start training")).toBeEnabled();
    const posts = writesOf(h.calls).slice(3);
    expect(posts.map((p) => p.path)).toEqual([
        "/v1/data/datasets/" + "d".repeat(64) + "/follow-ups/preview",
        "/v1/data/datasets/" + "d".repeat(64) + "/follow-ups",
        "/v1/data/datasets/" + "f".repeat(64) + "/eval-check",
        "/v1/managed-runs/prepare?include_blocked=true&include_capacity_retry=true",
    ]);
    const spec = {
        situation: "custom",
        change: "Our receiving desk closes at noon.",
        limit: 1,
        evidence_kind: "synthetic",
    };
    expect(JSON.parse(String(posts[0].options.body))).toEqual(spec);
    expect(JSON.parse(String(posts[1].options.body))).toEqual({
        ...spec,
        preview_digest: "7".repeat(64),
        approved_by: expect.any(String),
        approved_for_training: true,
        replies: [
            {
                id: "8".repeat(64),
                answer: "I will check the delivery window.",
                model_assisted: false,
            },
        ],
    });
});
it("discards an unfinished follow-up on a workspace change", async () => {
    const h = await startFollowUps();
    await button("Preview follow-ups").click();
    await page.getByLabelText("Your answer").fill("A confidential note");
    h.studio.epoch++;
    await expect
        .element(page.getByLabelText("Your answer"))
        .not.toBeInTheDocument();
    await expect
        .element(button("Save training version"))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(4);
});
it("refuses a preview with a different final-test fingerprint", async () => {
    const h = await startFollowUps();
    const route = h.route!;
    h.route = async (url, options) => {
        const r = await route(url, options);
        if (!url.endsWith("/follow-ups/preview")) return r;
        const result = await r.json();
        result.holdout_sha256.test = "a".repeat(64);
        return h.response(200, result);
    };
    await button("Preview follow-ups").click();
    await expect
        .element(page.getByText(/does not match the selected dataset/))
        .toBeVisible();
    await expect
        .element(page.getByLabelText("Your answer"))
        .not.toBeInTheDocument();
    await button("Keep original dataset").click();
    await expect.element(button("Start training")).toBeEnabled();
    expect(writesOf(h.calls)).toHaveLength(4);
});

it("drafts only the approved follow-up and preserves the edit and model credit through save", async () => {
    const { h } = show();
    h.studio.managed.catalog!.auto_recipe = true;
    const { received } = setupDraftModel(h);
    await pick();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Approved policy");
    await page.getByRole("checkbox").click();
    await button("Save and check evals").click();
    await expect.element(button("Start training")).toBeEnabled();
    await openTools();
    await button("Add follow-ups").click();
    await page.getByLabelText("Situation").selectOptions("custom");
    await page
        .getByLabelText("New message")
        .fill("I only have the morning free.");
    await button("Preview follow-ups").click();
    await button("Draft replies with a model").click();
    await page
        .getByLabelText("Draft with")
        .selectOptions(page.getByRole("option", { name: "writer · fixture" }));
    await page
        .getByRole("checkbox", { name: /I only have the morning/ })
        .click();
    expect(received).toEqual([]);
    await button("Approve and send 1 request").click();
    await expect.element(button("Edit A")).toBeVisible();
    expect(received).toEqual([
        "When can I collect?\n\nFollow-up\nI only have the morning free.",
    ]);
    await button("Edit A").click();
    const answer = "I can check which morning slots are open.";
    await page.getByLabelText("Your answer").fill(answer);
    await button("Use answer").click();
    await button("Review 1 answer").click();
    await expect
        .element(page.getByText(/Row 2 · Model assisted/))
        .toBeVisible();
    await expect.element(button("Save training version")).toBeDisabled();
    await page
        .getByRole("checkbox", { name: /I reviewed these replies/ })
        .click();
    await button("Save training version").click();
    await expect.element(button("Start training")).toBeEnabled();
    const posts = writesOf(h.calls);
    const saved = posts.find((p) => p.path.endsWith("/follow-ups"))!;
    expect(JSON.parse(String(saved.options.body)).replies).toEqual([
        { id: "8".repeat(64), answer, model_assisted: true },
    ]);
    for (const p of posts.filter(
        (p) =>
            p.path.includes("follow-ups") || p.path.endsWith("/reply-drafts"),
    )) {
        expect(
            new Headers(p.options.headers).get("X-Faraday-Profile-SHA256"),
        ).toBe("c".repeat(64));
    }
});

it("hides follow-ups for exact-match labels when reopening a dataset", async () => {
    const { h, pick, check } = savedCluster();
    await pick();
    await check.click();
    await expect
        .element(button("Start training on Google Cloud GKE"))
        .toBeEnabled();
    await expect.element(button("Add follow-ups")).not.toBeInTheDocument();
    await openTools();
    await button("Preview examples").click();
    await page.getByRole("checkbox", { name: "Use variant of row 2" }).click();
    await button("Approve 1 for training").click();
    await expect
        .element(button("Start training on Google Cloud GKE"))
        .toBeEnabled();
    const calls = writesOf(h.calls).filter((p) =>
        p.path.includes("/training-variants"),
    );
    expect(calls).toHaveLength(2);
    for (const p of calls)
        expect(
            new Headers(p.options.headers).get("X-Faraday-Profile-SHA256"),
        ).toBe("c".repeat(64));
});
it("saves follow-ups after reopening a customer cluster upload with an operator token", async () => {
    const { h, manifest, pick, check } = savedCluster();
    manifest.follow_ups_available = true;
    expect(h.studio.session?.email).toBeFalsy();
    await pick();
    await check.click();
    await openTools();
    await button("Add follow-ups").click();
    await button("Preview follow-ups").click();
    await page
        .getByLabelText("Your answer")
        .fill("I can check the available times again.");
    await button("Use answer").click();
    await button("Review 1 answer").click();
    await page
        .getByRole("checkbox", {
            name: /I reviewed these replies.*operator-token/,
        })
        .click();
    await button("Save training version").click();
    await expect
        .element(button("Start training on Google Cloud GKE"))
        .toBeEnabled();
    const posts = writesOf(h.calls);
    const follow = posts.filter((p) => p.path.includes("/follow-ups"));
    expect(follow).toHaveLength(2);
    for (const p of follow)
        expect(
            new Headers(p.options.headers).get("X-Faraday-Profile-SHA256"),
        ).toBe("c".repeat(64));
    expect(JSON.parse(String(follow[1].options.body)).approved_by).toBe(
        "operator-token",
    );
    expect(JSON.parse(String(posts.at(-1)?.options.body)).dataset).toBe(
        "f".repeat(64),
    );
});

it("recovers distinct decisions, adds approved context and rechecks the augmented dataset before training", async () => {
    const { h } = show();
    const base = h.route;
    h.route = async (url, options) => {
        const response = await base(url, options);
        if (url.endsWith("/eval-check")) {
            return h.response(200, {
                ...(await response.json()),
                training_gaps: true,
            });
        }
        return response;
    };
    const raw = [
        "Case ID,Request,Stock,Reserved,QA,Corrected Answer,Notes",
        "s1,Order 300,315,25,A,hold,private-canary",
        "s2,Order 300,315,15,A,ship,private-canary",
        "s3,Order 300,315,15,C,hold,private-canary",
        "s4,Order 150,160,5,B,ship,private-canary",
        "s5,Order 124,167,90,B,hold,private-canary",
        "s6,Order 280,310,30,B,ship,private-canary",
    ].join("\n");
    await page.getByLabelText(/CSV, TSV/).upload(new File([raw], "orders.csv"));
    await expect.element(page.getByText("6 ready")).toBeVisible();
    await expect
        .element(page.getByText(/Included with each request/))
        .toBeVisible();
    await button("Match a second file").click();
    const context =
        "Case ID,context,Notes\n" +
        [6, 1, 3, 5, 4, 2]
            .map((n) => "s" + n + ",Lead time " + n + " days,other-canary")
            .join("\n");
    await page
        .getByLabelText("Context file")
        .upload(new File([context], "facts.csv"));
    await button("Use matched context").click();
    await expect
        .element(page.getByText("Lead time 1 days", { exact: true }))
        .toBeVisible();
    await button("Edit row 2").click();
    await page
        .getByRole("textbox", { name: /^corrected answer$/i })
        .fill("ship");
    await button("Apply and recheck").click();
    await expect.element(button("Remove matched context")).toBeVisible();
    await expect
        .element(page.getByText("Lead time 1 days", { exact: true }))
        .toBeVisible();
    await button("Undo edit to row 2").click();
    await expect.element(button("Remove matched context")).toBeVisible();
    await button("Edit row 2").click();
    await page.getByRole("textbox", { name: /^case id$/i }).fill("s10");
    await button("Apply and recheck").click();
    await expect
        .element(button("Remove matched context"))
        .not.toBeInTheDocument();
    await expect.element(button("Match a second file")).toBeVisible();
    await button("Undo edit to row 2").click();
    await button("Match a second file").click();
    await page
        .getByLabelText("Context file")
        .upload(new File([context], "facts.csv"));
    await button("Use matched context").click();
    await page.getByLabelText("Reviewer").fill("Reviewer");
    await page.getByLabelText("Approval reference").fill("Policy");
    await page.getByRole("checkbox").click();
    expect(writesOf(h.calls)).toHaveLength(0);
    await button("Save and check evals").click();
    const pick = page.getByRole("checkbox", { name: "Use variant of row 2" });
    await expect.element(pick).toBeVisible();
    await expect.element(button("Start training")).not.toBeInTheDocument();
    const sent = writesOf(h.calls);
    const payload = JSON.parse(String(sent[0].options.body));
    expect(JSON.stringify(payload)).not.toMatch(/canary|Notes/);
    expect(JSON.parse(payload.rows[0].prompt)).toEqual({
        Request: "Order 300",
        Stock: "315",
        Reserved: "25",
        QA: "A",
        context: "Lead time 1 days",
    });
    expect(JSON.parse(String(sent.at(-1)?.options.body))).toEqual({
        recipe: "gaps",
        limit: 10,
    });
    await pick.click();
    await button("Approve 1 for training").click();
    await expect.element(button("Start training")).toBeEnabled();
    const requests = writesOf(h.calls);
    expect(requests.at(-2)?.path).toContain("f".repeat(64) + "/eval-check");
    expect(requests.at(-1)?.path).toContain("managed-runs/prepare");
    expect(requests.some((c) => c.path === "/v1/managed-runs")).toBe(false);
});
