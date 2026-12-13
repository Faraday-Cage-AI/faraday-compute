import { describe, expect, it } from "vitest";
import { trainingInputCommands } from "./training-inputs.ts";

const digest = "d".repeat(64);
const base = {
    filename: "plan-1-inputs.zip",
    plan_digest: digest,
    model_sha256: "a".repeat(64),
    volumes: [
        { role: "model", pvc: "base-model", path: "/models/base" },
        { role: "data", pvc: "dataset", path: "/datasets/ds/train.sft.jsonl" },
    ],
};

describe("training input commands", () => {
    it("stages and verifies a plan with a pinned model", () => {
        const commands = trainingInputCommands(base);
        expect(commands.reward).toBe(false);
        expect(commands.stage).toBe(
            [
                "faraday train stage plan-1-inputs.zip",
                `  --expected-plan-digest ${digest}`,
                "  --model-volume /mnt/model",
                "  --data-volume /mnt/data",
                "  --model-source /approved/model",
            ].join(" \\\n"),
        );
        expect(commands.verify).toBe(
            [
                "faraday train verify-inputs plan-1-inputs.zip",
                `  --expected-plan-digest ${digest}`,
                "  --model-volume /mnt/model",
                "  --data-volume /mnt/data",
            ].join(" \\\n"),
        );
    });

    it("asks for the model digest when the plan pins none", () => {
        const commands = trainingInputCommands({ ...base, model_sha256: null });
        expect(commands.stage).toBe(
            [
                "faraday train stage plan-1-inputs.zip",
                `  --expected-plan-digest ${digest}`,
                "  --model-volume /mnt/model",
                "  --data-volume /mnt/data",
                "  --model-digest MODEL_SHA256",
                "  --model-source /approved/model",
            ].join(" \\\n"),
        );
        expect(commands.verify).toContain("--model-digest MODEL_SHA256");
    });

    it("mounts and sources the reward model when the job has one", () => {
        const commands = trainingInputCommands({
            ...base,
            model_sha256: null,
            volumes: [
                ...base.volumes,
                { role: "reward", pvc: "reward-model", path: "/rewards/model" },
            ],
        });
        expect(commands.reward).toBe(true);
        expect(commands.stage).toBe(
            [
                "faraday train stage plan-1-inputs.zip",
                `  --expected-plan-digest ${digest}`,
                "  --model-volume /mnt/model",
                "  --data-volume /mnt/data",
                "  --reward-volume /mnt/reward",
                "  --model-digest MODEL_SHA256",
                "  --model-source /approved/model",
                "  --reward-source /approved/reward",
            ].join(" \\\n"),
        );
        expect(commands.verify).toBe(
            [
                "faraday train verify-inputs plan-1-inputs.zip",
                `  --expected-plan-digest ${digest}`,
                "  --model-volume /mnt/model",
                "  --data-volume /mnt/data",
                "  --reward-volume /mnt/reward",
                "  --model-digest MODEL_SHA256",
            ].join(" \\\n"),
        );
    });
});
