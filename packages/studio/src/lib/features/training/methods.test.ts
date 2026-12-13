import { describe, expect, it } from "vitest";
import {
    isTrainingMethod,
    isWorkflowMethod,
    trainingMethod,
    trainingMethodOptions,
    trainingMethods,
} from "./methods.ts";

describe("training methods", () => {
    it("lists every method in the original order with its card labels", () => {
        expect(
            trainingMethodOptions.map((o) => [o.method, o.kicker, o.badge]),
        ).toEqual([
            ["sft", "START HERE", "SFT"],
            ["sft_env", "TEACH TOOL USE", "SFT"],
            ["dpo", "PREFERENCE TUNING", "DPO"],
            ["reward", "RLHF · STAGE 1", "REWARD"],
            ["grpo", "RLHF · STAGE 2", "GRPO"],
            ["grpo_env", "WORKFLOW REWARDS", "GRPO"],
        ]);
    });

    it("names the dataset file each method trains on", () => {
        expect(
            Object.fromEntries(
                trainingMethodOptions.map((o) => [o.method, o.file]),
            ),
        ).toEqual({
            sft: "train.sft.jsonl",
            sft_env: "train.grpo.jsonl",
            dpo: "train.dpo.jsonl",
            reward: "train.dpo.jsonl",
            grpo: "train.rl.jsonl",
            grpo_env: "train.grpo.jsonl",
        });
        expect(trainingMethods.dpo.title).toBe("Learn preferences · DPO");
        expect(trainingMethods.sft.text).toBe(
            "Start here. Teach a model using inputs and your best answers.",
        );
    });

    it("recognizes method names and workflow methods", () => {
        expect(isTrainingMethod("grpo")).toBe(true);
        expect(isTrainingMethod("toString")).toBe(false);
        expect(trainingMethod("unknown").method).toBe("sft");
        expect(["sft_env", "grpo_env"].every(isWorkflowMethod)).toBe(true);
        expect(isWorkflowMethod("sft")).toBe(false);
    });
});
