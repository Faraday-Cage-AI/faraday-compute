import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { goto } from "$app/navigation";
import { endpoint } from "#lib/features/inference/playground/testing/fixtures.ts";
import {
    sagemakerCatalog,
    writesOf,
} from "#lib/features/training/testing/fixtures.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
    type Harness,
} from "#lib/test/studio-harness.ts";
import {
    canServeTrainedModel,
    modelServingLabel,
    openTrainedModel,
    trainedModelLease,
    trainedModelReady,
    tryOwnedModel,
} from "./open.ts";
import { trainedModel } from "./testing/fixtures.ts";

vi.mock("$app/navigation", () => ({ goto: vi.fn(async () => {}) }));
vi.mock("$app/paths", () => ({
    resolve: (route: string) => `/studio${route.replace(/\/\([^/]+\)/g, "")}`,
}));

beforeEach(() => {
    vi.mocked(goto).mockClear();
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const navigated = () => vi.mocked(goto).mock.calls.map(([url]) => String(url));

/** Answers the model read with `model` and every other read as the harness does. */
function serve(h: Harness, model: unknown) {
    h.route = async (path) =>
        path.startsWith("/v1/trained-models/")
            ? response(200, model)
            : h.normal(path);
}

describe("openTrainedModel", () => {
    it("opens a trained model titled by name with its base model as label", () => {
        const { studio } = createHarness();
        const m = trainedModel();
        openTrainedModel(studio, m);
        expect(studio.detail).toEqual({
            key: `trained-model:${m.id}`,
            title: "owned-a",
            label: "tiny",
            view: "trained-model",
            params: { id: m.id },
        });
        openTrainedModel(studio, { id: m.id });
        expect(studio.detail).toMatchObject({
            title: "Trained model",
            label: "Trained model",
        });
    });
});

describe("trained model serving", () => {
    it("labels serving states and shows the lease only while serving", () => {
        const m = trainedModel();
        expect(modelServingLabel(m)).toBe("Not serving");
        expect(
            modelServingLabel({ serving: { available: false, state: "odd" } }),
        ).toBe("Unavailable");
        expect(trainedModelLease(m)).toBe("Not serving");
        expect(
            trainedModelLease({
                serving: { ...m.serving, expires_at: 1_900_000_000 },
            }),
        ).toBe("Not serving");
        expect(
            trainedModelLease({
                serving: {
                    ...m.serving,
                    available: true,
                    expires_at: 1_900_000_000,
                },
            }),
        ).not.toBe("Not serving");
    });

    it("offers Serve again only without an active session, on SageMaker", () => {
        const m = trainedModel();
        const catalog = sagemakerCatalog();
        expect(canServeTrainedModel(m, catalog)).toBe(true);
        expect(canServeTrainedModel(m, null)).toBe(false);
        expect(
            canServeTrainedModel(
                { ...m, serving_session: "c".repeat(32) },
                catalog,
            ),
        ).toBe(false);
        expect(
            canServeTrainedModel({ ...m, access: { allowed: false } }, catalog),
        ).toBe(false);
        expect(
            canServeTrainedModel({ ...m, kind: "reward-model" }, catalog),
        ).toBe(false);
        expect(
            canServeTrainedModel(
                m,
                sagemakerCatalog({ execution: "local-qualification" }),
            ),
        ).toBe(false);
        expect(
            canServeTrainedModel(
                { ...m, serving: { ...m.serving, session_id: "d".repeat(32) } },
                catalog,
            ),
        ).toBe(false);
        expect(
            canServeTrainedModel(
                { ...m, serving: { ...m.serving, available: true } },
                catalog,
            ),
        ).toBe(false);
    });

    it("is ready only while serving with a lease that has not ended", () => {
        const m = trainedModel();
        const now = 1_900_000_000_000;
        expect(trainedModelReady(m, now)).toBe(false);
        const serving = { ...m.serving, available: true };
        expect(trainedModelReady({ serving }, now)).toBe(true);
        expect(
            trainedModelReady(
                { serving: { ...serving, expires_at: now / 1000 + 60 } },
                now,
            ),
        ).toBe(true);
        expect(
            trainedModelReady(
                { serving: { ...serving, expires_at: now / 1000 - 1 } },
                now,
            ),
        ).toBe(false);
    });
});

describe("tryOwnedModel", () => {
    it.each(["inference", "overview"] as const)(
        "checks only the selected AWS model when the destination is %s",
        async (page) => {
            const h = connectHarness(createHarness());
            const { studio } = h;
            const m = trainedModel();
            const name = "managed-orders";
            const target = endpoint(name, {
                aws: {
                    service: "sagemaker",
                    account_id: "123456789012",
                    region: "us-east-1",
                },
            });
            const check = "/v1/inference/endpoints/" + name + "/readiness";
            studio.inference.readiness[name] = { ready_for_smoke_test: true };
            h.route = (path) => {
                if (path.startsWith("/v1/trained-models/"))
                    return response(200, {
                        ...m,
                        serving: { ...m.serving, available: true, model: name },
                    });
                if (path === "/v1/inference/endpoints")
                    return response(200, [endpoint("other"), target]);
                if (path === check)
                    return response(200, {
                        state: "reachable",
                        ready_for_smoke_test: true,
                    });
                return h.normal(path);
            };
            vi.mocked(goto).mockImplementationOnce(async () => {
                studio.page = page;
            });
            await tryOwnedModel(studio, m.id);
            expect(studio.inference.model).toBe(name);
            expect(writesOf(h.calls).map((r) => r.path)).toEqual(
                page === "inference" ? [check] : [],
            );
            expect(studio.inference.readiness[name]).toEqual(
                page === "inference"
                    ? { state: "reachable", ready_for_smoke_test: true }
                    : undefined,
            );
        },
    );

    it("test_try_model_from_training_rechecks_current_serving_eligibility", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const model = {
            ...trainedModel(),
            serving: { available: false, model: "managed-model" },
        };
        serve(h, model);
        await expect(tryOwnedModel(studio, model.id)).rejects.toThrow(
            /not available/,
        );
        expect(h.calls[0].path).toBe(`/v1/trained-models/${model.id}`);
        expect(navigated()).toEqual([]);
        model.serving.available = true;
        await tryOwnedModel(studio, model.id);
        expect(navigated()).toEqual(["/studio/inference"]);
        expect(studio.inference.model).toBe("managed-model");
        expect(studio.inference.view).toBe("playground");
        expect(studio.inference.stream).toBe(false);
        const reply = deferred<Response>();
        h.route = (path) =>
            path.startsWith("/v1/trained-models/")
                ? reply.wait()
                : h.normal(path);
        const pending = tryOwnedModel(studio, model.id);
        studio.closeDetail();
        reply.resolve(response(200, model));
        await pending;
        expect(navigated()).toHaveLength(1);
        expect(writesOf(h.calls)).toHaveLength(0);
    });

    it("test_model_details_escape_content_and_inference_rechecks_availability_without_sending", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const m = trainedModel();
        serve(h, m);
        await expect(tryOwnedModel(studio, m.id)).rejects.toThrow(
            /not available/,
        );
        expect(navigated()).toEqual([]);
        serve(h, {
            ...m,
            serving: { ...m.serving, available: true, state: "serving" },
        });
        await tryOwnedModel(studio, m.id);
        expect(navigated()).toEqual(["/studio/inference"]);
        expect(studio.inference.model).toBe(m.serving.model);
        expect(studio.inference.stream).toBe(false);
        expect(writesOf(h.calls)).toHaveLength(0);
    });

    it("rejects a model whose serving lease has ended", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const m = trainedModel();
        serve(h, {
            ...m,
            serving: { ...m.serving, available: true, expires_at: 1 },
        });
        await expect(tryOwnedModel(studio, m.id)).rejects.toThrow(
            /not available/,
        );
        expect(navigated()).toEqual([]);
    });

    it("rereads usage first and waits for a request in flight", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const m = trainedModel();
        serve(h, { ...m, serving: { ...m.serving, available: true } });
        studio.inference.pending = true;
        await expect(tryOwnedModel(studio, m.id)).rejects.toThrow(
            "Finish the current inference request first.",
        );
        expect(h.calls).toHaveLength(0);
        studio.inference.pending = false;
        await tryOwnedModel(studio, m.id);
        expect(h.calls.map((call) => call.path)).toEqual(
            expect.arrayContaining([
                "/v1/inference/endpoints",
                "/v1/inference/requests",
                "/v1/inference/aliases",
            ]),
        );
        serve(h, { id: "broken" });
        await expect(tryOwnedModel(studio, m.id)).rejects.toThrow(
            "Model response is incomplete. Refresh to try again.",
        );
        expect(navigated()).toHaveLength(1);
    });
});
