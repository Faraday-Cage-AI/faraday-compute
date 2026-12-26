import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import {
    sagemakerCatalog,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openTrainedModel } from "./open.ts";
import { trainedModel } from "./testing/fixtures.ts";
import TrainedModelView from "./trained-model-view.svelte";
import type { TrainedModel } from "./types.ts";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const id = "a".repeat(32);
const path = `/v1/trained-models/${id}`;

interface Options {
    record?: TrainedModel;
    route?: (url: string) => Response | Promise<Response> | undefined;
    setup?: (h: Harness) => void;
    wait?: boolean;
    reviewEvaluation?: boolean;
}

async function show({
    record = trainedModel(),
    route,
    setup,
    wait = true,
    reviewEvaluation = false,
}: Options = {}) {
    const h = connectHarness(createHarness());
    const state = { record };
    h.route = async (url) => {
        const answer = route?.(url);
        if (answer) return answer;
        if (url === path) return response(200, state.record);
        return h.normal(url);
    };
    setup?.(h);
    openTrainedModel(h.studio, { id }, { reviewEvaluation });
    const context = studioContext(h.studio);
    render(TrainedModelView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
    if (wait)
        await expect
            .element(page.getByRole("button", { name: "Model files" }))
            .toBeVisible();
    return { h, state };
}

it("test_model_details_escape_content_and_inference_rechecks_availability_without_sending", async () => {
    const m = {
        ...trainedModel(),
        name: "<img src=x onerror=alert(1)>",
        base_model: '"<script>',
        source: {
            name: "<b>approved</b>",
            evidence_kind: "synthetic",
        },
    };
    const { h, state } = await show({ record: m });

    expect(h.studio.detail?.title).toBe("<img src=x onerror=alert(1)>");
    expect(h.studio.detail?.label).toBe('"<script>');
    await expect
        .element(page.getByText("<b>approved</b> · synthetic", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Not serving", { exact: true }).first())
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Try model" }))
        .not.toBeInTheDocument();
    expect(document.body.querySelector("img, script, b")).toBeNull();

    state.record = {
        ...m,
        serving: { ...m.serving, available: true, state: "serving" },
    };
    const ready = await show({ record: state.record });
    const tryModel = page.getByRole("button", { name: "Try model" });
    await expect.element(tryModel).toBeVisible();
    ready.state.record = m;
    await tryModel.click();
    await expect
        .poll(() => ready.h.studio.notice.message)
        .toBe("This model is not available for inference. Refresh its status.");
    expect(gotoCalls).toEqual([]);

    ready.state.record = state.record;
    await tryModel.click();
    await expect.poll(() => gotoCalls).toEqual(["/studio/inference"]);
    expect(ready.h.studio.inference.model).toBe(m.serving.model);
    expect(ready.h.studio.inference.stream).toBe(false);
    expect(writesOf(ready.h.calls)).toHaveLength(0);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("shows the training facts, the lease only while serving and the model identity", async () => {
    const m = trainedModel();
    await show({ record: m });

    await expect
        .element(page.getByText("SFT · examples", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("80 steps", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("4 / 4 passed", { exact: true }))
        .toBeVisible();
    await page.getByRole("button", { name: "Model identity" }).click();
    await expect
        .element(page.getByText(m.model_sha256 as string, { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(m.artifact_sha256 as string, { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(/Model files are verified when opened\.$/))
        .toBeVisible();
});

it("reopens a verified cluster checkpoint and reviews its held-out tests without a deployment", async () => {
    const owner = {
        provider: "gcp",
        owner: "customer",
        workspace: "home",
        reference_suffix: "d-a1",
    } as const;
    const destination = {
        execution: "kubernetes",
        profile_sha256: "2".repeat(64),
        customer_compute: owner,
    };
    const record = {
        ...trainedModel(),
        base_sha256: "1".repeat(64),
        evaluation: {
            ...trainedModel().evaluation!,
            dataset_sha256: "f".repeat(64),
        },
    };
    const prefix = `/v1/managed-runs/${id}`;
    const { h } = await show({
        record,
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog({
                execution: "kubernetes",
                customer_compute: owner,
                compute: {
                    profile_sha256: destination.profile_sha256,
                    serve_saved: true,
                },
                compute_rate: {
                    hourly_usd: "2",
                    run_overhead_usd: "0.10",
                    cleanup_seconds: 0,
                },
                evaluation_only: { base: false, checkpoint: true },
            });
        },
        route: (p) => {
            const q = {
                ...destination,
                run_id: id,
                serving_seconds: 900,
                artifact_sha256: record.artifact_sha256,
                quote_sha256: "a".repeat(64),
                max_serving_usd: "0.600000",
                hourly_usd: "2",
                session_pricing: {
                    overhead_usd: "0.10",
                    options: [
                        { hourly_usd: "2", full_session_usd: "0.600000" },
                    ],
                },
                cleanup_seconds: 0,
            };
            if (p.startsWith(prefix + "/recheck?"))
                return response(200, {
                    ...q,
                    serving_requests: 0,
                    target: "checkpoint",
                    base_sha256: record.base_sha256,
                    checkpoint_sha256: record.model_sha256,
                    test_sha256: record.evaluation.dataset_sha256,
                    max_samples: 4,
                });
            if (p.startsWith(prefix + "/serve?"))
                return response(200, {
                    ...q,
                    serving_requests: 5,
                    action: "start",
                    idle_seconds: 120,
                    inference_reserve_per_request_usd: "0.01",
                });
        },
    });
    await page
        .getByRole("button", { name: "Review checkpoint evaluation" })
        .click();
    await expect
        .element(page.getByText("Google Cloud GKE · Project ending in d-a1"))
        .toBeVisible();
    await expect.element(page.getByText(/0.600000 maximum hold/)).toBeVisible();
    await expect
        .element(page.getByRole("region", { name: "Session cost estimate" }))
        .toHaveTextContent(/Cluster pool.*\$2\/h.*\$0\.6/);
    await expect
        .element(page.getByRole("button", { name: "Review base check" }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Start inference" }).click();
    await expect
        .element(page.getByText(/Project ending in d-a1 .*No training charge/))
        .toBeVisible();
    await expect
        .element(page.getByText("Use NVIDIA L4 only"))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText("First request"))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText(/Use the cluster’s inference pool/))
        .toBeVisible();
    expect(h.calls.at(-1)?.path).not.toMatch(/ready_at|l4_only/);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("offers Start inference for saved weights that passed evaluation on SageMaker", async () => {
    const { h } = await show({
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
        },
    });

    await page.getByRole("button", { name: "Start inference" }).click();

    await expect.poll(() => h.studio.form).not.toBeNull();
    await expect
        .poll(() =>
            h.calls.some((c) =>
                c.path.startsWith(`/v1/managed-runs/${id}/serve?`),
            ),
        )
        .toBe(true);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([false, true])(
    "hands the exact saved model to MCP without starting a session (warm %s)",
    async (warm) => {
        const profile = "1".repeat(64);
        const model = trainedModel();
        if (warm) model.serving_session = "d".repeat(32);
        const { h } = await show({
            record: model,
            setup: ({ studio }) => {
                studio.managed.catalog = sagemakerCatalog({
                    compute: { profile_sha256: profile, serve_saved: true },
                    customer_compute: {
                        owner: "customer",
                        provider: "aws",
                        workspace: "home",
                        reference_suffix: "4321",
                    },
                });
            },
        });
        await page.getByRole("button", { name: "Use MCP" }).click();
        const dialog = page.getByRole("dialog", { name: "Faraday MCP" });
        await expect.element(dialog).toHaveTextContent("Preview inference");
        await dialog.getByText("Full prompt").click();
        await expect.element(dialog).toHaveTextContent(
            JSON.stringify({
                goal: "infer",
                expected_workspace: "home",
                expected_tenant: h.studio.workspace!.tenant,
                run_id: id,
                expected_profile_sha256: profile,
                expected_artifact_sha256: model.artifact_sha256,
            }),
        );
        await expect.element(dialog).not.toHaveTextContent(model.name);
        expect(writesOf(h.calls)).toHaveLength(0);
        h.studio.managed.catalog!.compute!.profile_sha256 = "9".repeat(64);
        await expect.element(dialog).not.toBeInTheDocument();
        h.studio.managed.catalog!.customer_compute!.workspace =
            "ws-" + "7".repeat(16);
        await expect
            .element(page.getByRole("button", { name: "Use MCP" }))
            .not.toBeInTheDocument();
    },
);

it.each(["failed run", "failed evaluation"])(
    "excludes a %s from the inference handoff",
    async (failure) => {
        const record = trainedModel();
        if (failure === "failed run") record.phase = "failed";
        else record.evaluation!.gate_passed = false;
        await show({
            record,
            setup: ({ studio }) => {
                studio.managed.catalog = sagemakerCatalog({
                    compute: {
                        profile_sha256: "1".repeat(64),
                        serve_saved: true,
                    },
                });
            },
        });
        expect(
            page.getByRole("button", { name: "Use MCP" }).query(),
        ).toBeNull();
    },
);

it("shows View session instead of Start inference while a session exists", async () => {
    const { h } = await show({
        record: { ...trainedModel(), serving_session: "d".repeat(32) },
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
        },
    });

    await expect
        .element(page.getByRole("button", { name: "Start inference" }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "View session" }).click();
    expect(h.studio.detail).toMatchObject({
        key: `managed-run:${"d".repeat(32)}`,
        view: "managed-run",
    });
});

it("opens the training run of the saved weights", async () => {
    const { h } = await show();

    await expect
        .element(page.getByRole("button", { name: "Start inference" }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "View training run" }).click();
    expect(h.studio.detail).toMatchObject({
        key: `managed-run:${id}`,
        view: "managed-run",
    });
});

it("explains blocked source access and keeps the model files closed", async () => {
    await show({
        record: {
            ...trainedModel(),
            access: {
                allowed: false,
                detail: "<i>Source permission revoked</i>",
            },
        },
    });

    await expect
        .element(
            page.getByText("<i>Source permission revoked</i>", { exact: true }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Model files" }))
        .toBeDisabled();
    await expect
        .element(page.getByText("Access blocked", { exact: true }))
        .toBeVisible();
});

it("lists the verified model files and gives a command for large ones", async () => {
    const big = 64 * 1048576;
    await show({
        route: (url) =>
            url === `/v1/managed-runs/${id}/artifact`
                ? response(200, {
                      model: {
                          files: {
                              "model.safetensors": {
                                  sha256: "e".repeat(64),
                                  bytes: big,
                              },
                          },
                      },
                      adapter: {
                          files: {
                              "<b>adapter.json</b>": {
                                  sha256: "f".repeat(64),
                                  bytes: 10,
                              },
                          },
                      },
                  })
                : undefined,
    });

    await page.getByRole("button", { name: "Model files" }).click();
    await expect
        .element(page.getByRole("heading", { name: "Merged model" }))
        .toBeVisible();
    await expect
        .element(page.getByText("<b>adapter.json</b>", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("10 B", { exact: true })).toBeVisible();
    await expect
        .element(page.getByText("64 MiB", { exact: true }))
        .toBeVisible();
    await page
        .getByRole("button", {
            name: "Download command merged/model.safetensors",
        })
        .click();
    await expect
        .element(page.getByText(/curl -q --fail/))
        .toHaveTextContent(
            `/v1/managed-runs/${id}/files/merged/model.safetensors`,
        );
    expect(document.querySelector("section b")).toBeNull();
});

it("drops a model that loads after another record opened", async () => {
    const reply = deferred<Response>();
    const { h } = await show({
        wait: false,
        route: (url) => (url === path ? reply.wait() : undefined),
    });
    await expect.poll(() => reply.requested).toBe(true);
    h.studio.openDetail({
        key: "trained-model:other",
        title: "Other",
        label: "Trained model",
        view: "trained-model",
        params: { id: "b".repeat(32) },
    });
    reply.resolve(response(200, trainedModel()));

    await expect.poll(() => h.studio.detail?.title).toBe("Other");
    await expect
        .element(page.getByRole("button", { name: "Model files" }))
        .not.toBeInTheDocument();
});

it("says when the model could not be loaded", async () => {
    await show({
        wait: false,
        route: (url) =>
            url === path ? response(200, { id: "bad" }) : undefined,
    });

    await expect
        .element(page.getByText("This model could not be loaded."))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Model response is incomplete. Refresh to try again.",
            ),
        )
        .toBeVisible();
});

const reviewPath = "/v1/managed-runs/prepare?include_blocked=true";
const profile = "6".repeat(64),
    version = "7".repeat(64);
const eligible = () => {
    const m = trainedModel();
    m.source = { ...m.source, id: "4".repeat(64), kind: "datasets" };
    m.base_sha256 = "1".repeat(64);
    m.evaluation = { ...m.evaluation!, dataset_sha256: "8".repeat(64) };
    return m;
};
function weightsPlan(quoteId: string, maxSteps: number) {
    const m = eligible();
    const source = {
        run_id: m.id,
        model_sha256: m.model_sha256,
        artifact_sha256: m.artifact_sha256,
        test_sha256: m.evaluation!.dataset_sha256,
        catalog_sha256: m.base_sha256,
    };
    return {
        request: {
            id: quoteId,
            name: "sft-aaaaaaaa",
            model: "tiny",
            weights_from: source,
            source: { id: m.source.id, kind: "datasets" },
            recipe: { method: "sft", max_steps: maxSteps, lora_rank: 8 },
            serving_requests: 0,
            serving_seconds: 900,
            training_timeout_seconds: 900,
            max_training_usd: "1.236250",
            max_serving_usd: "1.236250",
        },
        workflow: {
            model_sha256: m.model_sha256,
            test_file_sha256: source.test_sha256,
            serving_requests: 0,
            version_sha256: version,
            profile_sha256: profile,
            limits_usd: {
                training: "1.236250",
                evaluation_and_serving: "1.236250",
                requests: "0.000000",
                combined: "2.472500",
            },
        },
        profile_sha256: profile,
        compute_hold_usd: "2.472500",
        inference_hold_usd: "0.000000",
        next_action: "approve_training",
        reserved: false,
    };
}
const chooseButton = (name: string) =>
    page.getByRole("button", { name, exact: true });
async function openWeights(
    change: (q: ReturnType<typeof weightsPlan>) => object = (q) => q,
) {
    const { h } = await show({
        record: eligible(),
        setup(h) {
            h.studio.managed.catalog = sagemakerCatalog({
                compute: { profile_sha256: profile },
                start_from_weights: true,
                profile: "pilot",
                compute_rate: {
                    instance_types: ["ml.g5.xlarge", "ml.g6.xlarge"],
                    hourly_usd: "1.54",
                },
            });
            const route = h.route;
            h.route = async (url, options) => {
                if (url === reviewPath) {
                    const draft = JSON.parse(String(options.body));
                    return response(
                        200,
                        change(weightsPlan(draft.id, draft.max_steps)),
                    );
                }
                if (url === "/v1/managed-runs" && options.method === "POST") {
                    const request = JSON.parse(String(options.body));
                    return response(202, {
                        id: request.id.replaceAll("-", ""),
                        request,
                        phase: "queued",
                        revision: 1,
                        compute: [],
                        progress: {},
                    });
                }
                return route(url, options);
            };
        },
    });
    await chooseButton("Start from weights").click();
    return h;
}

it("evaluates the fresh optimizer on the original split, only after a pinned review", async () => {
    const h = await openWeights();
    await expect
        .element(page.getByText(/step 0 with a fresh optimizer/))
        .toBeVisible();
    await page.getByRole("spinbutton", { name: "New steps" }).fill("4");
    await chooseButton("Review cost").click();
    await expect
        .element(page.getByText("4 new steps · $2.4725 maximum hold"))
        .toBeVisible();
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([reviewPath]);
    await expect
        .element(
            page.getByText("SageMaker · pilot · ml.g5.xlarge or ml.g6.xlarge"),
        )
        .toBeVisible();
    const draft = JSON.parse(String(writesOf(h.calls)[0].options.body));
    expect(draft).toMatchObject({
        start_from: id,
        max_steps: 4,
        serving_requests: 0,
        method: "sft",
        dataset: "4".repeat(64),
    });
    await chooseButton("Start new run").click();
    const result = writesOf(h.calls)[1];
    expect(result.path).toBe("/v1/managed-runs");
    expect(JSON.parse(String(result.options.body))).toEqual(
        weightsPlan(draft.id, 4).request,
    );
    const headers = new Headers(result.options.headers);
    expect(headers.get("X-Faraday-Profile-SHA256")).toBe(profile);
    expect(headers.get("X-Faraday-Workflow-SHA256")).toBe(version);
    await expect
        .poll(() => h.studio.detail?.params?.id)
        .toBe(draft.id.replaceAll("-", ""));
    expect(writesOf(h.calls)).toHaveLength(2);
    expect(h.studio.modelInventory.awaiting).toEqual([
        draft.id.replaceAll("-", ""),
    ]);
});
it("keeps training available during a separate inference session", async () => {
    const model = eligible();
    model.serving_session = "9".repeat(32);
    model.serving.available = true;
    const { h } = await show({
        record: model,
        setup(h) {
            h.studio.managed.catalog = sagemakerCatalog({
                start_from_weights: true,
            });
        },
    });
    await expect.element(chooseButton("View session")).toBeVisible();
    await chooseButton("Start from weights").click();
    await expect.element(chooseButton("Review cost")).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});
it("pins an explicit GPU and refuses a quote with another placement", async () => {
    const h = await openWeights();
    await page
        .getByRole("combobox", { name: "GPU" })
        .selectOptions("ml.g6.xlarge");
    await chooseButton("Review cost").click();
    await expect
        .element(page.getByText(/estimate doesn’t match/))
        .toBeVisible();
    expect(
        JSON.parse(String(writesOf(h.calls)[0].options.body)).instance_type,
    ).toBe("ml.g6.xlarge");
    expect(writesOf(h.calls)).toHaveLength(1);
});
it("invalidates a quote on edit and never launches on cancel", async () => {
    const h = await openWeights();
    await page.getByRole("spinbutton").fill("0");
    await expect.element(chooseButton("Review cost")).toBeDisabled();
    await page.getByRole("spinbutton").fill("9");
    await chooseButton("Review cost").click();
    await chooseButton("Edit steps").click();
    await expect.element(chooseButton("Start new run")).not.toBeInTheDocument();
    await chooseButton("Cancel").click();
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([reviewPath]);
});
it.each(["parent", "weights", "split", "cost", "requests"])(
    "blocks a mismatched %s in a new run",
    async (field) => {
        const h = await openWeights((q) => {
            if (field === "parent")
                q.request.weights_from.run_id = "f".repeat(32);
            if (field === "weights") q.workflow.model_sha256 = "f".repeat(64);
            if (field === "split")
                q.request.weights_from.test_sha256 = "f".repeat(64);
            if (field === "cost") q.request.max_training_usd = "220";
            if (field === "requests") q.request.serving_requests = 5;
            return q;
        });
        await chooseButton("Review cost").click();
        await expect
            .element(page.getByRole("alert"))
            .toHaveTextContent(/estimate doesn’t match/);
        await expect
            .element(chooseButton("Start new run"))
            .not.toBeInTheDocument();
        expect(writesOf(h.calls).map((c) => c.path)).toEqual([reviewPath]);
    },
);
it("keeps the quote read-only when the GPU limit is reached", async () => {
    const h = await openWeights((q) => ({
        ...q,
        launch_blocked: { reason: "active_runs" },
        next_action: "recheck_capacity",
    }));
    await chooseButton("Review cost").click();
    await expect
        .element(page.getByText(/All run slots are in use/))
        .toBeVisible();
    await expect.element(chooseButton("Start new run")).not.toBeInTheDocument();
    await chooseButton("Check again").click();
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([
        reviewPath,
        reviewPath,
    ]);
});

it("shows the shortfall on saved weights without enabling training or reserving compute", async () => {
    const h = await openWeights((q) => ({
        ...q,
        launch_blocked: {
            reason: "compute",
            required_usd: q.compute_hold_usd,
            available_usd: "1.145502",
        },
        next_action: "recheck_capacity",
    }));
    await chooseButton("Review cost").click();
    await expect
        .element(
            page.getByText(
                "Compute needs $2.4725. $1.145502 is available. Nothing reserved.",
            ),
        )
        .toBeVisible();
    await expect.element(chooseButton("Start new run")).not.toBeInTheDocument();
    await expect.element(chooseButton("Check again")).toBeEnabled();
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([reviewPath]);
});

const exportPath = "/v1/managed-runs/" + id + "/adapter-review";
const filePath = "/v1/managed-runs/" + id + "/adapter/";
const exportModel = { ...trainedModel(), base_sha256: "1".repeat(64) };
async function adapterReport(bytes = 3, digest?: string) {
    const { sha256 } = await import("#lib/features/training/files.ts");
    const checkpoint = {
        base_sha256: exportModel.base_sha256,
        files: {
            "adapter_config.json": {
                bytes: 2,
                sha256: await sha256(new Blob(["{}"])),
            },
            "adapter_model.safetensors": {
                bytes,
                sha256: digest ?? (await sha256(new Blob(["ABC"]))),
            },
        },
    };
    return {
        run_id: id,
        artifact_sha256: exportModel.artifact_sha256,
        checkpoint,
        checkpoint_sha256: await sha256(new Blob([JSON.stringify(checkpoint)])),
        format: "peft-safetensors",
        permitted_use: "copy_for_evaluation",
        starts_compute: false,
        evidence_kind: "synthetic",
        rank: 16,
        layers: 28,
    };
}

it("pins the reviewed adapter in a read-only MCP check and handles blocked clipboard access", async () => {
    const report = await adapterReport();
    const writeText = vi
        .fn<(text: string) => Promise<void>>()
        .mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText } });
    const { h } = await show({
        record: { ...exportModel, name: "Untrusted row text" },
        route(url) {
            if (url === exportPath) return response(200, report);
        },
    });
    await page.getByRole("button", { name: "Export LoRA" }).click();
    await page.getByText("Check transfer destinations").click();
    const copy = page.getByRole("button", { name: "Copy MCP check" });
    await copy.click();
    expect(writeText).toHaveBeenCalledTimes(1);
    const text = writeText.mock.calls[0][0];
    expect(text).toContain("quote_checkpoint_transfer without a destination");
    expect(text).not.toContain("Untrusted row text");
    const scope = { workspace_id: "home" };
    const args = {
        compute_target: "default",
        run_id: id,
        expected_workspace: "home",
        expected_tenant: "synthetic",
        expected_artifact_sha256: exportModel.artifact_sha256,
        expected_checkpoint_sha256: report.checkpoint_sha256,
    };
    expect(text.match(/\{[^{}]+\}/g)?.map((part) => JSON.parse(part))).toEqual([
        scope,
        { ...scope, ...args },
        args,
    ]);
    expect(text).toContain("replace compute_target with that exact name");
    writeText.mockRejectedValueOnce(new Error("denied"));
    await copy.click();
    await expect.element(page.getByText(/Clipboard unavailable/)).toBeVisible();
    await expect
        .element(page.getByText(/Call quote_checkpoint_transfer/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    expect(h.downloads).toHaveLength(0);
});

it("keeps host storage out of the private MCP workspace", async () => {
    const report = await adapterReport();
    const { h } = await show({
        record: exportModel,
        setup(h) {
            h.studio.workspace!.private_mcp_directory = "/tmp/private";
        },
        route(url) {
            if (url === exportPath) return response(200, report);
        },
    });
    await page.getByRole("button", { name: "Export LoRA" }).click();
    await expect.element(page.getByText("SHA-256 checksums")).toBeVisible();
    await expect
        .element(page.getByText("Check transfer destinations"))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("checks only the LoRA pair, verifies a download and drops a changed file", async () => {
    const report = await adapterReport();
    const { h } = await show({
        record: exportModel,
        route(url) {
            if (url === exportPath) return response(200, report);
            if (url.startsWith(filePath))
                return new Response(url.endsWith("json") ? "{}" : "XBC");
        },
    });
    expect(h.calls.some((c) => c.path === exportPath)).toBe(false);
    await page.getByRole("button", { name: "Export LoRA" }).click();
    await expect
        .element(page.getByRole("region", { name: "LoRA export" }))
        .toHaveTextContent(/28\s+layers checked/);
    await page.getByText("SHA-256 checksums").click();
    await expect
        .element(page.getByText(report.checkpoint_sha256, { exact: true }))
        .toBeVisible();
    await page.getByText("Import on another machine").click();
    await expect
        .element(page.getByText(/faraday managed import-adapter/))
        .toBeVisible();
    await page
        .getByRole("button", { name: "Download adapter_config.json" })
        .click();
    await expect
        .poll(() => h.downloads.map((d) => d.filename))
        .toEqual(["adapter_config.json"]);
    await page
        .getByRole("button", { name: "Download adapter_model.safetensors" })
        .click();
    await expect
        .element(page.getByRole("button", { name: "Check again" }))
        .toBeVisible();
    expect(h.downloads).toHaveLength(1);
    expect(h.calls.some((c) => c.path.endsWith("/artifact"))).toBe(false);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("blocks a mismatched approval and offers a command for large LoRA files", async () => {
    const report = await adapterReport(64 * 1024 ** 2);
    const workspaceId = "ws-c0dec0dec0dec0de";
    const prefix = "/w/" + workspaceId;
    let changed = true;
    const { h } = await show({
        record: exportModel,
        setup(h) {
            h.studio.workspaceId = workspaceId;
        },
        route(url) {
            if (url === prefix + path) return response(200, exportModel);
            if (url === prefix + exportPath)
                return response(
                    200,
                    changed
                        ? { ...report, checkpoint_sha256: "f".repeat(64) }
                        : report,
                );
        },
    });
    await page.getByRole("button", { name: "Export LoRA" }).click();
    await expect
        .element(page.getByText(/Couldn’t verify this adapter/))
        .toBeVisible();
    changed = false;
    await page.getByRole("button", { name: "Check again" }).click();
    await page
        .getByRole("button", {
            name: "Download command adapter_model.safetensors",
        })
        .click();
    await expect.element(page.getByText(/curl -q --fail/)).toBeVisible();
    await expect
        .element(page.getByText(/curl -q --fail/))
        .toHaveTextContent(
            "$url" + prefix + filePath + "adapter_model.safetensors",
        );
    expect(h.calls.some((c) => c.path.includes(filePath))).toBe(false);
    expect(h.downloads).toHaveLength(0);
});

it("keeps customer data out of the synthetic adapter transfer flow", async () => {
    const { h } = await show({
        record: { ...exportModel, source: { evidence_kind: "customer" } },
    });
    expect(
        page.getByRole("button", { name: "Export LoRA" }).elements(),
    ).toHaveLength(0);
    expect(h.calls.some((c) => c.path === exportPath)).toBe(false);
});

const privateModel: TrainedModel = {
    ...trainedModel(),
    phase: "failed",
    base_sha256: "4".repeat(64),
    source: { kind: "datasets", evidence_kind: "synthetic" },
    evaluation: null,
    first_evaluation: {
        metric: "exact_match",
        max_samples: 14,
        held_out: 10,
        min_score: 0.9,
        test_sha256: "f".repeat(64),
    },
};

function privateCatalog(h: Harness) {
    h.studio.workspace!.workspace_role = "operator";
    h.studio.managed.catalog = sagemakerCatalog({
        evaluation_only: { base: true, checkpoint: true },
    });
}

it.each([false, true])(
    "reviews one zero-traffic estimate from a saved model or the original run (direct=%s)",
    async (reviewEvaluation) => {
        const { h } = await show({
            record: privateModel,
            reviewEvaluation,
            setup: privateCatalog,
            route: (url) =>
                url ===
                `/v1/managed-runs/${id}/recheck?target=checkpoint&serving_seconds=900&include_blocked=true`
                    ? response(200, {
                          ...privateModel.first_evaluation,
                          run_id: id,
                          target: "checkpoint",
                          first_evaluation: true,
                          base_sha256: privateModel.base_sha256,
                          checkpoint_sha256: privateModel.model_sha256,
                          artifact_sha256: privateModel.artifact_sha256,
                          serving_seconds: 900,
                          serving_requests: 0,
                          cleanup_seconds: 1800,
                          max_serving_usd: "1.236250",
                          quote_sha256: "a".repeat(64),
                      })
                    : undefined,
        });
        if (!reviewEvaluation)
            await page
                .getByRole("button", { name: "Review evaluation" })
                .click();
        await expect
            .element(page.getByText(/1.236250 maximum hold/))
            .toBeVisible();
        expect(
            h.calls.filter((c) => c.path.includes("/recheck?")),
        ).toHaveLength(1);
        await expect
            .element(page.getByRole("button", { name: "Start evaluation" }))
            .toBeVisible();
        await page.getByRole("button", { name: "Cancel" }).click();
        await expect
            .element(
                page.getByRole("button", {
                    name: /Start inference|Review base|Retry with|Start from weights/,
                }),
            )
            .not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it.each(["viewer", undefined] as const)(
    "keeps private checks read-only for role %s",
    async (role) => {
        const { h } = await show({
            record: privateModel,
            reviewEvaluation: true,
            setup: (h) => {
                privateCatalog(h);
                h.studio.workspace!.workspace_role = role;
            },
        });
        await expect
            .element(page.getByText(/Ask a workspace operator/))
            .toBeVisible();
        await expect
            .element(
                page.getByRole("button", {
                    name: /Review evaluation|Start evaluation/,
                }),
            )
            .not.toBeInTheDocument();
        expect(h.calls.some((c) => c.path.includes("/recheck"))).toBe(false);
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it("links to the separate result without treating the original as passed", async () => {
    const child = "b".repeat(32);
    const { h } = await show({
        record: {
            ...privateModel,
            first_evaluation: undefined,
            evaluation_run_id: child,
        },
        setup: privateCatalog,
    });
    await expect
        .element(
            page.getByRole("button", {
                name: /Review evaluation|Start inference/,
            }),
        )
        .not.toBeInTheDocument();
    await expect.element(page.getByText("Recheck saved")).toBeVisible();
    await expect
        .element(page.getByText("Not evaluated"))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "View evaluation result" }).click();
    expect(h.studio.detail?.params?.id).toBe(child);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([
    { source: { kind: "datasets", evidence_kind: "customer" } },
    { access: { allowed: false } },
    { serving_session: "b".repeat(32) },
    { phase: "evaluation_failed" },
])(
    "withholds private recovery when the model is ineligible %o",
    async (fields) => {
        const { h } = await show({
            record: { ...privateModel, ...fields },
            setup: privateCatalog,
        });
        await expect
            .element(
                page.getByRole("button", {
                    name: /Review evaluation|Start inference/,
                }),
            )
            .not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it("reviews a limited AWS retry without publishing or retraining an ungraded model", async () => {
    const m = trainedModel();
    const { h } = await show({
        record: {
            ...m,
            phase: "failed",
            method: "sft",
            source: { ...m.source, evidence_kind: "synthetic" },
            evaluation: null,
            capacity_retry: {
                serving_requests: 4,
                serving_seconds: 900,
                idle_seconds: 300,
            },
        },
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
        },
    });
    await expect
        .element(page.getByRole("button", { name: "Start inference" }))
        .not.toBeInTheDocument();
    await page
        .getByRole("button", { name: "Retry with saved weights" })
        .click();
    await expect
        .poll(() =>
            h.calls.some((c) =>
                c.path.startsWith(
                    `/v1/managed-runs/${id}/serve?serving_seconds=900&serving_requests=4&idle_seconds=300`,
                ),
            ),
        )
        .toBe(true);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("saves a large LoRA file through the signed-in workspace without a token in the UI", async () => {
    const { sha256 } = await import("#lib/features/training/files.ts");
    const workspace = "ws-acde1234abcd4321";
    const prefix = "/w/" + workspace;
    const name = "adapter_model.safetensors";
    const payload = new Uint8Array(33 * 1024 ** 2);
    payload[0] = 17;
    payload[payload.length - 1] = 21;
    const blob = new Blob([payload]);
    const expected = await sha256(blob);
    const report = await adapterReport(blob.size, expected);
    // Exercise Chromium's real staged write. Only the picker and the operator are doubles.
    const root = await navigator.storage.getDirectory();
    const output = crypto.randomUUID();
    const handle = await root.getFileHandle(output, { create: true });
    const choose = vi.fn(async () => handle);
    vi.stubGlobal("showSaveFilePicker", choose);
    let damaged = true;
    try {
        const { h } = await show({
            record: exportModel,
            setup(h) {
                h.studio.workspaceId = workspace;
            },
            route(url) {
                if (url === prefix + path) return response(200, exportModel);
                if (url === prefix + exportPath) return response(200, report);
                if (url === prefix + filePath + name) {
                    if (damaged) payload[0] = 19;
                    return new Response(damaged ? new Blob([payload]) : blob);
                }
            },
        });
        await page.getByRole("button", { name: "Export LoRA" }).click();
        const save = page.getByRole("button", { name: "Save to disk " + name });
        await save.click();
        await expect
            .element(page.getByText(/Size or checksum mismatch/))
            .toBeVisible();
        expect((await handle.getFile()).size).toBe(0);
        damaged = false;
        await save.click();
        await expect
            .element(page.getByText("Saved and verified"))
            .toBeVisible();
        expect(await sha256(await handle.getFile())).toBe(expected);
        expect(choose).toHaveBeenCalledWith({ suggestedName: name });
        await save.click();
        await expect
            .element(page.getByText(/already has content/))
            .toBeVisible();
        expect(
            h.calls.filter((call) => call.path === prefix + filePath + name),
        ).toHaveLength(2);
        expect(h.downloads).toHaveLength(0);
        expect(writesOf(h.calls)).toHaveLength(0);
        expect(await sha256(await handle.getFile())).toBe(expected);
    } finally {
        await root.removeEntry(output);
    }
}, 30000);

it("cancel aborts a pending transfer and discards the unverified copy", async () => {
    const idPath = "/v1/managed-runs/" + id;
    const name = "model-00002.safetensors";
    const weight = idPath + "/files/merged/" + name;
    const manifest = {
        model: {
            files: {
                [name]: { bytes: 64 * 1024 ** 2, sha256: "d".repeat(64) },
            },
        },
        adapter: { files: {} },
    };
    const reply = deferred<Response>();
    const abort = vi.fn(async () => {});
    const close = vi.fn(async () => {});
    vi.stubGlobal("showSaveFilePicker", async () => ({
        getFile: async () => ({ size: 0 }),
        createWritable: async () => ({ abort, close }),
    }));
    const { h } = await show({
        route(url) {
            if (url === idPath + "/artifact") return response(200, manifest);
            if (url === weight) return reply.wait();
        },
    });
    await page.getByRole("button", { name: "Model files" }).click();
    await page
        .getByRole("button", { name: "Save to disk merged/" + name })
        .click();
    await expect.poll(() => reply.requested).toBe(true);
    await page
        .getByRole("button", { name: "Cancel download merged/" + name })
        .click();
    expect(
        h.calls.find((c) => c.path === weight)?.options.signal?.aborted,
    ).toBe(true);
    reply.resolve(new Response("partial"));
    await expect.element(page.getByText("Download canceled")).toBeVisible();
    expect(abort).toHaveBeenCalledOnce();
    expect(close).not.toHaveBeenCalled();
});
