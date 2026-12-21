import type { ManagedWorkflow } from "./types.ts";

export interface SamplePlan {
    split: "dev";
    intermediate: true;
    separate_worker: false;
    delivery: "after_training" | "during_training";
    dev_sha256: string;
    every_steps: number;
    steps: number[];
    prompts: number;
    max_new_tokens: number;
    max_output_tokens: number;
}

export interface SampleHistory {
    run_id: string;
    plan: SamplePlan;
    state:
        | "pending"
        | "running"
        | "unavailable"
        | "expired"
        | "context_limit"
        | "interrupted"
        | "complete";
    prompts?: string[];
    rounds: {
        step: number;
        answers: {
            matched: boolean;
            tokens: number;
            at_limit: boolean;
            text?: string;
        }[];
    }[];
}

function valid(plan: SamplePlan) {
    return (
        plan.split === "dev" &&
        plan.intermediate === true &&
        plan.separate_worker === false &&
        ["during_training", "after_training"].includes(plan.delivery) &&
        /^[a-f0-9]{64}$/.test(plan.dev_sha256) &&
        Number.isInteger(plan.prompts) &&
        plan.prompts >= 1 &&
        plan.prompts <= 3 &&
        Number.isInteger(plan.max_new_tokens) &&
        plan.max_new_tokens >= 1 &&
        plan.max_new_tokens <= 24 &&
        Number.isInteger(plan.every_steps) &&
        plan.every_steps >= 1 &&
        Array.isArray(plan.steps) &&
        plan.steps.length > 0 &&
        plan.steps.length <= 8 &&
        plan.steps.every(
            (step, i) => step === plan.every_steps * (i + 1) && step < 10000,
        ) &&
        plan.max_output_tokens ===
            plan.steps.length * plan.prompts * plan.max_new_tokens
    );
}

export function reviewedSamples(
    plan: ManagedWorkflow | undefined,
    every: unknown,
    steps: unknown,
) {
    const proposed = plan?.development_samples;
    if (every === undefined) return proposed === undefined;
    return (
        !!plan?.version_sha256 &&
        !!proposed &&
        valid(proposed) &&
        proposed.every_steps === every &&
        typeof steps === "number" &&
        proposed.steps.length === Math.floor((steps - 1) / proposed.every_steps)
    );
}

export function checkSamples(
    result: SampleHistory,
    runId: string,
    plan: SamplePlan,
    includeText: boolean,
) {
    const data = result.plan;
    if (
        result.run_id !== runId ||
        !valid(data) ||
        data.dev_sha256 !== plan.dev_sha256 ||
        data.every_steps !== plan.every_steps ||
        data.steps.length !== plan.steps.length ||
        data.prompts !== plan.prompts ||
        data.max_new_tokens !== plan.max_new_tokens ||
        data.delivery !== plan.delivery ||
        !Array.isArray(result.rounds) ||
        ![
            "pending",
            "running",
            "unavailable",
            "expired",
            "context_limit",
            "interrupted",
            "complete",
        ].includes(result.state) ||
        (result.state === "complete") !==
            (result.rounds.length === plan.steps.length) ||
        (includeText && result.rounds.length
            ? result.prompts?.length !== plan.prompts ||
              result.prompts.some(
                  (p) => typeof p !== "string" || !p.length || p.length > 8192,
              )
            : result.prompts !== undefined) ||
        result.rounds.some(
            (round, i) =>
                round.step !== plan.steps[i] ||
                round.answers.length !== plan.prompts ||
                round.answers.some(
                    (a) =>
                        typeof a.matched !== "boolean" ||
                        typeof a.at_limit !== "boolean" ||
                        !Number.isInteger(a.tokens) ||
                        a.tokens < 1 ||
                        a.tokens > plan.max_new_tokens ||
                        (includeText
                            ? typeof a.text !== "string" || a.text.length > 8192
                            : a.text !== undefined),
                ),
        )
    )
        throw new Error("Check the development results again.");
    return result;
}
