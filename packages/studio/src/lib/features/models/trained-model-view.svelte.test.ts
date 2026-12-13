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
}

async function show({
    record = trainedModel(),
    route,
    setup,
    wait = true,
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
    openTrainedModel(h.studio, { id });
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

it("offers Serve again for saved weights that passed evaluation on SageMaker", async () => {
    const { h } = await show({
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
        },
    });

    await page.getByRole("button", { name: "Serve again" }).click();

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

it("shows View session instead of Serve again while a session exists", async () => {
    const { h } = await show({
        record: { ...trainedModel(), serving_session: "d".repeat(32) },
        setup: (h) => {
            h.studio.managed.catalog = sagemakerCatalog();
        },
    });

    await expect
        .element(page.getByRole("button", { name: "Serve again" }))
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
        .element(page.getByRole("button", { name: "Serve again" }))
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
    await expect
        .element(page.getByText("64.00 MB", { exact: true }))
        .toBeVisible();
    await page
        .getByRole("button", {
            name: "Download command merged/model.safetensors",
        })
        .click();
    await expect
        .element(page.getByText(/^curl --fail/))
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
