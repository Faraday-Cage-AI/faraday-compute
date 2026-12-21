import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    response,
} from "#lib/test/studio-harness.ts";
import { managedCost, retryManagedRun, submitManagedRun } from "./managed.ts";
import {
    compatibleModels,
    managedAllowedMethods,
    managedLearningRate,
    managedModelOptions,
    managedObjectives,
    managedRewards,
    managedRunRequest,
} from "./run-request.ts";
import { managedRun as record, writesOf } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

describe("managed run requests", () => {
    it("test_allowances_round_up_and_only_supported_methods_and_feedback_are_submitted", () => {
        expect(managedCost("1", 1)).toBe("0.000278");
        expect(managedCost("0.000001", 1, "0.000001")).toBe("0.000002");
        expect(managedCost("1.234567", 86400, "0.000001")).toBe("29.629609");
        const c = {
            models: [
                {
                    name: "base",
                    kind: "causal-lm",
                    methods: ["sft", "grpo_env", "dpo", "reward", "grpo"],
                },
                { name: "score", kind: "reward-model", methods: ["reward"] },
            ],
        };
        expect(managedAllowedMethods(c, "base")).toEqual([
            "sft",
            "dpo",
            "reward",
            "grpo",
        ]);
        expect(managedModelOptions(c)).toHaveLength(1);
        const values = {
            name: "run",
            source: "a".repeat(64),
            model: "base",
            "recipe.method": "sft",
            "recipe.max_steps": 80,
            "evaluation.max_samples": 4,
            max_training_usd: "0.000001",
            max_serving_usd: "1.234567",
            training_timeout_seconds: 120,
            serving_seconds: 120,
            serving_requests: 5,
            reward_model: "score",
            feedback_origin: "human",
            feedback_ref: "review-1",
        };
        const sft = managedRunRequest(
            { ...values, "recipe.sample_every_steps": 0 },
            "client-id",
        );
        const sampling = { "recipe.sample_every_steps": 20 };
        expect(
            managedRunRequest({ ...values, ...sampling }, "client-id").recipe,
        ).toMatchObject({ sample_every_steps: 20 });
        expect(sft.source).toEqual({ kind: "datasets", id: "a".repeat(64) });
        expect(sft.recipe).toEqual({ method: "sft", max_steps: 80 });
        expect(sft.evaluation).toEqual({ max_samples: 4 });
        expect(sft.max_serving_usd).toBe("1.234567");
        expect("feedback_origin" in sft).toBe(false);
        expect("reward_model" in sft).toBe(false);
        const rl = managedRunRequest(
            { ...values, ...sampling, "recipe.method": "grpo" },
            "client-id",
        );
        expect(rl.recipe).not.toHaveProperty("sample_every_steps");
        expect(rl.reward_model).toBe("score");
        expect("feedback_origin" in rl).toBe(false);
        const reward = managedRunRequest(
            { ...values, "recipe.method": "reward" },
            "client-id",
        );
        expect(reward.feedback_ref).toBe("review-1");
        expect("reward_model" in reward).toBe(false);
        // A reward model has no evaluation or serving stage.
        expect(reward.max_serving_usd).toBe("0");
        expect(reward.serving_seconds).toBe(1);
        expect(reward.serving_requests).toBe(1);
        expect(reward.evaluation).toEqual({});
    });

    it("offers methods some chat model supports, its models and default learning rates", () => {
        const c = {
            models: [
                { name: "a", kind: "causal-lm", methods: ["dpo", "grpo"] },
                { name: "b", kind: "causal-lm", methods: ["sft", "dpo"] },
                { name: "score", kind: "reward-model", methods: ["reward"] },
            ],
        };
        expect(managedObjectives(c)).toEqual(["sft", "dpo", "grpo"]);
        expect(compatibleModels(c, "dpo")).toEqual(["a", "b"]);
        expect(compatibleModels(c, "reward")).toEqual([]);
        expect(managedLearningRate("sft")).toBe(0.0002);
        expect(managedLearningRate("dpo")).toBe(0.00005);
        expect(managedLearningRate("reward")).toBe(0.00005);
        expect(managedLearningRate("grpo")).toBe(0.000005);
    });

    it("test_grpo_reward_choices_follow_the_dataset_and_base_model", () => {
        const trained = {
            models: [],
            reward_models: [
                {
                    name: "rm-1",
                    label: "support-rm",
                    run_id: "c".repeat(32),
                    feedback_origin: "human",
                    dataset: "data-1",
                    models: ["base"],
                },
                { name: "rm-2", dataset: "data-2" },
                { name: "rm-any" },
            ],
        };
        expect(managedRewards(trained, "data-1", "base")).toEqual([
            { value: "rm-1", label: "support-rm · human · cccccccc" },
            { value: "rm-any", label: "rm-any" },
        ]);
        expect(
            managedRewards(trained, "data-1", "other").map((r) => r.value),
        ).toEqual(["rm-any"]);
        // Without trained reward models, the catalog's reward models are offered.
        const registered = {
            models: [
                { name: "base", kind: "causal-lm", methods: ["grpo"] },
                { name: "score", kind: "reward-model", methods: ["reward"] },
            ],
        };
        expect(managedRewards(registered, "data-1", "base")).toEqual([
            { value: "score", label: "score" },
        ]);
    });

    it("rejects compute rates that are not exact decimals", () => {
        expect(() => managedCost("1e3", 1)).toThrow("Invalid compute rate");
        expect(() => managedCost("0.0000001", 1)).toThrow(
            "Invalid compute rate",
        );
        expect(() => managedCost("-1", 1)).toThrow("Invalid compute rate");
        expect(managedCost("2.5", 3600, "0.25")).toBe("2.750000");
    });

    it("ignores malformed catalog models and models without a managed method", () => {
        const c = {
            models: [
                null,
                { name: "plain" },
                { name: "workflow", kind: "causal-lm", methods: ["sft_env"] },
                { name: "base", kind: "causal-lm", methods: ["dpo"] },
            ],
        };
        expect(managedModelOptions(c).map((m) => m.name)).toEqual(["base"]);
        expect(managedAllowedMethods(c, "workflow")).toEqual([]);
        expect(managedAllowedMethods(c, "missing")).toEqual([]);
    });

    it("test_draft_submission_keeps_exact_route_and_never_sends_bound_fields", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const draft = {
            id: "draft-id",
            digest: "reviewed",
            spec: { method: "reward", max_steps: 42 },
        };
        const values = {
            name: "injected",
            source: "wrong",
            model: "other",
            "recipe.method": "sft",
            "recipe.max_steps": 99,
            "recipe.max_length": 2048,
            feedback_origin: "human",
            feedback_ref: "review",
            max_training_usd: "1",
            max_serving_usd: "2",
        };
        const body = managedRunRequest(values, record().id, draft);
        expect(body.expected_digest).toBe("reviewed");
        expect(body.recipe).toEqual({ max_length: 2048 });
        expect(body.feedback_origin).toBe("human");
        for (const key of ["name", "source", "model"])
            expect(key in body).toBe(false);
        h.route = async () => {
            throw new Error("lost reply");
        };
        const path = "/v1/managed-runs/drafts/draft-id";
        await submitManagedRun(studio, body, path);
        const saved = studio.managed.pending?.body;
        body.expected_digest = "changed";
        h.route = async () => response(200, record("queued"));
        // A retry takes no route or body: it resends the pending request as it was.
        await retryManagedRun(studio);
        const writes = writesOf(h.calls);
        expect(writes[1].path).toBe(path);
        expect(writes[1].options.body).toBe(saved);
        expect(studio.managed.pending).toBeNull();
    });
});
