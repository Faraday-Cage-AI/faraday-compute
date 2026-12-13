import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
import {
    draftModels,
    learningDraftModelChoices,
    learningDraftModelHint,
    learningDraftModelValue,
    loadLearningDraftModels,
    manualDraftModel,
} from "./draft-models.ts";
import type { ManagedCatalog } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const catalog: ManagedCatalog = {
    available: true,
    models: [
        { name: "base", kind: "causal-lm", methods: ["sft", "dpo"] },
        { name: "tools", kind: "causal-lm", methods: ["sft_env", "grpo_env"] },
        { name: "scorer", kind: "reward-model", methods: ["reward"] },
    ],
};

describe("learning draft models", () => {
    it("test_draft_model_choices_support_native_methods_and_preserve_unavailable_selections", () => {
        const values = (method: string, selected?: string) =>
            learningDraftModelChoices(catalog, method, selected).map(
                (o) => o.value,
            );
        expect(values("sft")).toEqual(["", "base", manualDraftModel]);
        expect(values("sft_env")).toEqual(["", "tools", manualDraftModel]);
        expect(values("reward")).toEqual(["", manualDraftModel]);
        const changed = learningDraftModelChoices(catalog, "grpo_env", "base");
        expect(changed.find((o) => o.value === "base")?.label).toBe(
            "base · Saved choice",
        );
        const unknown = learningDraftModelChoices(
            null,
            "sft",
            "org/model@revision",
        );
        expect(unknown[1].value).toBe("org/model@revision");
        expect(
            learningDraftModelValue({
                model_choice: "base",
                custom_model_choice: "ignored",
            }),
        ).toBe("base");
        expect(
            learningDraftModelValue({
                model_choice: "",
                custom_model_choice: "ignored",
            }),
        ).toBe(null);
        expect(
            learningDraftModelValue({
                model_choice: manualDraftModel,
                custom_model_choice: " org/model@revision ",
            }),
        ).toBe("org/model@revision");
        expect(() =>
            learningDraftModelValue({
                model_choice: manualDraftModel,
                custom_model_choice: "  ",
            }),
        ).toThrow(/Choose later/);
    });

    it("explains loading, failures, manual and unregistered choices and offline compute", () => {
        const state = { catalog: null, loading: false, failed: false };
        const offline = { ...catalog, available: false };
        expect(
            learningDraftModelHint({ ...state, loading: true }, "sft", ""),
        ).toBe("Loading models…");
        expect(
            learningDraftModelHint({ ...state, failed: true }, "sft", ""),
        ).toMatch(/still save your draft/);
        expect(learningDraftModelHint(state, "sft", manualDraftModel)).toMatch(
            /Registration is checked/,
        );
        expect(
            learningDraftModelHint({ ...state, catalog }, "reward", "base"),
        ).toMatch(/isn’t registered for this method/);
        expect(learningDraftModelHint(state, "sft", "")).toMatch(
            /Models can be added later/,
        );
        expect(
            learningDraftModelHint(
                { ...state, catalog: offline },
                "sft",
                "base",
            ),
        ).toMatch(/Compute is offline/);
        expect(
            learningDraftModelHint({ ...state, catalog }, "sft", "base"),
        ).toBe("");
    });

    it("applies only the latest catalog read for the current form and keeps the last catalog on failure", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const models = draftModels(studio);
        expect(draftModels(studio)).toBe(models);
        h.route = async () => h.response(200, catalog);
        await loadLearningDraftModels(studio, models, () => true);
        expect(models).toMatchObject({
            catalog,
            loading: false,
            failed: false,
        });
        expect(studio.managed.catalog).toEqual(catalog);

        h.route = async () => h.response(503, {});
        await loadLearningDraftModels(studio, models, () => true);
        expect(models).toMatchObject({ catalog, loading: false, failed: true });

        h.route = async () => h.response(200, { models: "broken" });
        await loadLearningDraftModels(studio, models, () => true);
        expect(models.failed).toBe(true);

        studio.managed.catalog = null;
        const gate = deferred<Response>();
        h.route = () => gate.wait();
        let open = true;
        const pending = loadLearningDraftModels(studio, models, () => open);
        open = false;
        gate.resolve(h.response(200, { ...catalog, available: false }));
        await pending;
        expect(studio.managed.catalog).toBe(null);
        expect(models.loading).toBe(true);

        const first = deferred<Response>();
        h.route = () => first.wait();
        const older = loadLearningDraftModels(studio, models, () => true);
        h.route = async () => h.response(200, catalog);
        await loadLearningDraftModels(studio, models, () => true);
        first.resolve(h.response(200, { models: [], available: false }));
        await older;
        expect(models.catalog).toEqual(catalog);
        expect(h.calls.every((c) => c.options.method === undefined)).toBe(true);
    });
});
