/** A training method a plan or learning draft can use. */
export type TrainingMethod =
    "sft" | "sft_env" | "dpo" | "reward" | "grpo" | "grpo_env";

export interface TrainingMethodOption {
    method: TrainingMethod;
    /** The method's name in a select, such as "Learn from examples · SFT". */
    title: string;
    /** The method card's heading. */
    short: string;
    /** What the method does, shown on its card and under the method select. */
    text: string;
    /** The prepared dataset file the method trains on. */
    file: string;
    /** The small label above the card heading. */
    kicker: string;
    /** The method's short name on its card, such as "SFT". */
    badge: string;
}

/** Every training method, in the order Studio offers them. */
export const trainingMethodOptions: readonly TrainingMethodOption[] = [
    {
        method: "sft",
        title: "Learn from examples · SFT",
        short: "Examples",
        text: "Start here. Teach a model using inputs and your best answers.",
        file: "train.sft.jsonl",
        kicker: "START HERE",
        badge: "SFT",
    },
    {
        method: "sft_env",
        title: "Learn a workflow · SFT",
        short: "Workflow examples",
        text: "Teach the model which tool to call and how to finish the task using reviewed workflow recordings. Start here before workflow RL.",
        file: "train.grpo.jsonl",
        kicker: "TEACH TOOL USE",
        badge: "SFT",
    },
    {
        method: "dpo",
        title: "Learn preferences · DPO",
        short: "Preferences",
        text: "Use preferred and rejected answers. No separate reward model is needed.",
        file: "train.dpo.jsonl",
        kicker: "PREFERENCE TUNING",
        badge: "DPO",
    },
    {
        method: "reward",
        title: "Train a reward model",
        short: "Reward model",
        text: "Learn a scoring model from reviewed preference pairs. This is the first stage of RLHF.",
        file: "train.dpo.jsonl",
        kicker: "RLHF · STAGE 1",
        badge: "REWARD",
    },
    {
        method: "grpo",
        title: "Improve with rewards · GRPO",
        short: "RLHF",
        text: "Generate answers and improve against your trained reward model. Human feedback provenance is required to label a run RLHF.",
        file: "train.rl.jsonl",
        kicker: "RLHF · STAGE 2",
        badge: "GRPO",
    },
    {
        method: "grpo_env",
        title: "Practice a workflow · RL",
        short: "Workflow RL",
        text: "Practice recorded tool tasks with verifiable rewards. Use a prepared environment and a model with a supported tool-calling template.",
        file: "train.grpo.jsonl",
        kicker: "WORKFLOW REWARDS",
        badge: "GRPO",
    },
];

/** The training methods by name. */
export const trainingMethods = Object.fromEntries(
    trainingMethodOptions.map((option) => [option.method, option]),
) as Readonly<Record<TrainingMethod, TrainingMethodOption>>;

/** Whether `method` names a training method. */
export function isTrainingMethod(method: unknown): method is TrainingMethod {
    return typeof method === "string" && Object.hasOwn(trainingMethods, method);
}

/** The option for `method`, or SFT's for an unknown name. */
export function trainingMethod(method: unknown): TrainingMethodOption {
    return isTrainingMethod(method)
        ? trainingMethods[method]
        : trainingMethods.sft;
}

/** Methods that train on a workflow environment rather than a dataset. */
export function isWorkflowMethod(method: unknown): boolean {
    return method === "sft_env" || method === "grpo_env";
}
