import type { TrainingInputs } from "./types.ts";

export interface TrainingInputCommands {
    /** Whether the job mounts a reward model volume. */
    reward: boolean;
    /** Copies the inputs into the mounted volumes and verifies them. */
    stage: string;
    /** Rechecks the mounted inputs without copying. */
    verify: string;
}

/** The `faraday train stage` and `verify-inputs` commands for a training input package. */
export function trainingInputCommands(
    inputs: Pick<
        TrainingInputs,
        "filename" | "plan_digest" | "model_sha256" | "volumes"
    >,
): TrainingInputCommands {
    const reward = inputs.volumes.some((v) => v.role === "reward");
    const args = [
        inputs.filename,
        `--expected-plan-digest ${inputs.plan_digest}`,
        "--model-volume /mnt/model",
        "--data-volume /mnt/data",
    ];
    if (reward) args.push("--reward-volume /mnt/reward");
    if (!inputs.model_sha256) args.push("--model-digest MODEL_SHA256");
    const common = args.join(" \\\n  ");
    const stage = `faraday train stage ${common} \\\n  --model-source /approved/model${reward ? " \\\n  --reward-source /approved/reward" : ""}`;
    return { reward, stage, verify: `faraday train verify-inputs ${common}` };
}
