import type { Component } from "svelte";
import { displayAccount } from "./customer-compute.ts";
import { componentSection } from "#lib/forms/component-section.ts";
import {
    FormState,
    type FieldPatch,
    type FieldSpec,
    type FieldUpdate,
    type FormValues,
} from "#lib/forms/index.ts";
import type { DataArtifact } from "#lib/features/data/types.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import {
    managedCost,
    managedMethodLabels,
    managedMoney,
    managedMicros,
    submitManagedRun,
    trainingProfile,
    type ManagedMethod,
} from "./managed.ts";
import { runPath } from "./run-api.ts";
import { gpuOptions } from "./gpu.ts";
import { trainingRate } from "./training-pricing.ts";
import { openManagedRun } from "./open.ts";
import {
    compatibleModels,
    managedLearningRate,
    managedModelOptions,
    managedObjectives,
    managedRewards,
    managedRunRequest,
} from "./run-request.ts";
import type { LearningDraft, ManagedCatalog } from "./types.ts";

export interface ManagedRunFormOptions {
    /** Starts the run from this reviewed draft, which fixes its data, model and method. */
    draft?: LearningDraft | null;
    rewardRunId?: string;
}

/** What the run form's summary and request preview need besides the live values. */
export interface RunFormContext {
    setReview: (blocked: boolean, version?: string, retryUsd?: string) => void;
    /** The run ID the client chose. Every check and submission of this opening uses it. */
    id: string;
    epoch: number;
    catalog: ManagedCatalog;
    draft: LearningDraft | null;
    fields: readonly FieldSpec[];
    update: FieldUpdate;
}

const contexts = new WeakMap<FormRequest, RunFormContext>();

/** The context of `request` when it is a run form. */
export function runFormContext(
    request: FormRequest | null,
): RunFormContext | undefined {
    return request ? contexts.get(request) : undefined;
}

/** The live value saying whether a draft's run may start, or why not. */
export const draftReadyKey = "draft_ready";

const evaluationMetrics = new Set(["json_match", "exact_match", "contains"]);

// The fields a reviewed draft fixes. Its run form leaves them out.
const boundFields = new Set([
    "name",
    "source",
    "model",
    "recipe.method",
    "recipe.max_steps",
]);
const grpoFields = [
    "reward_model",
    "recipe.num_generations",
    "recipe.max_completion_length",
    "recipe.kl_beta",
];
const rewardFields = ["feedback_origin", "feedback_ref"];
const servingFields = [
    "max_serving_usd",
    "serving_seconds",
    "serving_requests",
    "evaluation.metric",
    "evaluation.min_score",
    "evaluation.max_samples",
    "evaluation.max_tokens",
    "evaluation.request_timeout_seconds",
];

// Loaded on use, so the module's unit tests run without SvelteKit.
async function goTo(page: "/(app)/training" | "/(app)/data"): Promise<void> {
    const [{ goto }, { resolve }] = await Promise.all([
        import("$app/navigation"),
        import("$app/paths"),
    ]);
    await goto(resolve(page));
}

/** The prepared datasets of the catalog's project, which a new run can train on. */
export function runFormDatasets(
    studio: Studio,
    catalog: Pick<ManagedCatalog, "project">,
): DataArtifact[] {
    return (
        (studio.workspace?.artifacts ?? []) as unknown as DataArtifact[]
    ).filter(
        (a) =>
            a.kind === "datasets" &&
            (!a.project || a.project === catalog.project),
    );
}

/** The run's method: the draft's, else the form's. */
export function runFormMethod(
    values: FormValues,
    draft: Pick<LearningDraft, "spec"> | null,
): string {
    return draft?.spec.method || String(values["recipe.method"] ?? "");
}

/** The compute rate line: lowest GPU rates first when the catalog lists them. */
export function runFormRateLabel(
    catalog: ManagedCatalog,
    selected?: unknown,
): string {
    if (catalog.execution === "local-qualification")
        return "Local CPU · Synthetic data only";
    const rate = catalog.compute_rate;
    const rates = rate?.gpu_rates;
    if (
        typeof selected === "string" &&
        selected &&
        rate?.instance_types?.includes(selected)
    ) {
        if (rates?.training[selected] && rates.serving[selected]) {
            return `Training ${managedMoney(rates.training[selected])}/h · Serving ${managedMoney(rates.serving[selected])}/h · ${managedMoney(trainingRate(rate, selected))}/h max`;
        }
        return `${selected} · ${managedMoney(rate.hourly_usd)}/h max`;
    }
    if (!rates) return `${managedMoney(rate?.hourly_usd)} / compute hour`;
    const lowest = (set: Record<string, string>) =>
        managedMoney(Math.min(...Object.values(set).map(Number)));
    return (
        `Training from ${lowest(rates.training)}/h · Serving from ` +
        `${lowest(rates.serving)}/h · ${managedMoney(rate.hourly_usd)}/h max`
    );
}

const validSeconds = (value: unknown) =>
    typeof value === "number" &&
    Number.isInteger(value) &&
    value >= 1 &&
    value <= 86400;

/** Admission reserves the entered caps, even when the time limits cost less. */
export function runFormBudget(
    catalog: ManagedCatalog,
    values: FormValues,
    method: string,
) {
    const rate = catalog.compute_rate;
    const available = catalog.compute_allowance?.available_usd;
    const reward = method === "reward";
    const training = values.training_timeout_seconds;
    const serving = reward ? 0 : values.serving_seconds;
    const cap = String(values.max_training_usd);
    const other = reward ? "0" : String(values.max_serving_usd);
    if (
        !rate ||
        catalog.execution === "local-qualification" ||
        !available ||
        ![available, cap, other].every((v) =>
            /^\d{1,18}(?:\.\d{1,6})?$/.test(v),
        ) ||
        !validSeconds(training) ||
        (!reward && !validSeconds(serving))
    )
        return null;

    const cleanup = rate.cleanup_seconds || 0;
    const minimum = (seconds: number, overhead = false) =>
        managedCost(
            trainingRate(rate, values.instance_type),
            seconds + cleanup,
            overhead ? rate.run_overhead_usd : "0",
        );
    const required = minimum(Number(training), true);
    const evaluation = reward ? "0" : minimum(Number(serving));
    let funds = managedMicros(available);
    const allowance = catalog.compute_allowance;
    // The API floors available funds at zero. Include existing excess commitments
    // so this estimate agrees with the server after an operator lowers the limit.
    if (
        funds === 0n &&
        allowance?.limit_usd &&
        allowance.held_usd &&
        allowance.recorded_charges_usd
    ) {
        const balance =
            managedMicros(allowance.limit_usd) -
            managedMicros(allowance.held_usd) -
            managedMicros(allowance.recorded_charges_usd);
        if (balance < 0n) funds = balance;
    }
    const maxTraining = managedMicros(cap);
    const maxServing = managedMicros(other);
    const hold = maxTraining + maxServing;
    const needed = managedMicros(required) + managedMicros(evaluation);
    const display = (amount: bigint) =>
        managedMoney(Number(amount) / 1_000_000);
    let problem = "";
    if (maxTraining < managedMicros(required))
        problem =
            "The training allowance is below the amount required for this time limit.";
    else if (maxServing < managedMicros(evaluation))
        problem =
            "The evaluation and serving allowance is below the amount required for this time limit.";
    else if (hold > funds) {
        const floor =
            managedMicros(minimum(1, true)) +
            (reward ? 0n : managedMicros(minimum(1)));
        const hint =
            floor > funds
                ? "Shorter time limits won’t fit. Ask the operator to review the compute limit."
                : needed > funds
                  ? "Shorten the time limits and reduce the allowances."
                  : "Reduce the allowances to match the time limits.";
        problem = display(hold - funds) + " over budget. " + hint;
    }
    return {
        hold: display(hold),
        problem,
        reduce:
            hold > needed &&
            maxTraining >= managedMicros(required) &&
            maxServing >= managedMicros(evaluation)
                ? {
                      training: required,
                      serving: reward ? undefined : evaluation,
                      total: display(needed),
                  }
                : null,
    };
}

/** The allowance the time limits need, or what to fix first. */
export function runFormCost(
    catalog: ManagedCatalog,
    values: FormValues,
    method: string,
): string {
    const rate = catalog.compute_rate;
    if (!rate) return "";
    const cleanup = rate.cleanup_seconds || 0;
    const training = values.training_timeout_seconds;
    const serving = values.serving_seconds;
    const trainingCost = () =>
        managedMoney(
            managedCost(
                trainingRate(rate, values.instance_type),
                (training as number) + cleanup,
                rate.run_overhead_usd,
            ),
        );
    if (method === "reward")
        return validSeconds(training)
            ? `${trainingCost()} training. Saves a scorer for GRPO. No inference endpoint.`
            : "Choose a training time limit.";
    if (!validSeconds(training) || !validSeconds(serving))
        return "Choose time limits from 1 to 86,400 seconds.";
    return (
        `Required allowance: ${trainingCost()} training + ` +
        `${managedMoney(managedCost(trainingRate(rate, values.instance_type), (serving as number) + cleanup))} evaluation and serving.` +
        (rate.cleanup_seconds ? " Includes a cleanup reserve." : "") +
        (values.serving_requests === 0 && catalog.save_after_evaluation
            ? " The GPU stops after evaluation. Start inference later from Models."
            : catalog.idle_limit_seconds || catalog.session_defaults
              ? ` The GPU stops after ${catalog.idle_limit_seconds ?? catalog.session_defaults?.idle_seconds} idle seconds or at the time limit, whichever comes first.`
              : "")
    );
}

/** Every field of the run form, before `runFormUpdate` patches them. */
export function runFormFields(
    catalog: ManagedCatalog,
    datasets: readonly Pick<DataArtifact, "id" | "name">[],
    method: string,
): FieldSpec[] {
    const rate = catalog.compute_rate ?? { hourly_usd: "0" };
    const gpu = gpuOptions(catalog);
    const objectives = managedObjectives(catalog);
    const compatible = compatibleModels(catalog, method);
    const defaults = catalog.session_defaults;
    const useDefault =
        method === "sft" && defaults && compatible.includes(defaults.sft_model);
    const maxTraining = catalog.time_limits?.training_seconds || 86400;
    const maxServing = catalog.time_limits?.serving_seconds || 86400;
    const trainingTime = Math.min(900, maxTraining);
    const servingTime = Math.min(900, maxServing);
    const cleanup = rate.cleanup_seconds || 0;
    const number = (
        name: string,
        label: string,
        value: number,
        min: number,
        max: number,
        step: number | "any" = 1,
    ): FieldSpec => ({
        name,
        label,
        value,
        type: "number",
        min,
        max,
        step,
        required: true,
        advanced: true,
    });
    const money = "[0-9]+(?:\\.[0-9]{1,6})?";
    return [
        {
            name: "name",
            label: "Run name",
            required: true,
            maxLength: 20,
            pattern: "[a-z][a-z0-9]*(?:-[a-z0-9]+)*",
            placeholder: "support-v1",
            hint: "Up to 20 characters. Start with a letter; use lowercase letters, numbers and single hyphens.",
        },
        {
            name: "source",
            label: "Dataset",
            required: true,
            value: "",
            options: [
                { value: "", label: "Choose prepared data" },
                ...datasets.map((d) => ({
                    value: d.id,
                    label: d.name ?? d.id,
                })),
            ],
        },
        {
            name: "recipe.method",
            label: "Training method",
            required: true,
            value: method,
            options: objectives.map((value) => ({
                value,
                label: managedMethodLabels[value],
            })),
        },
        {
            name: "model",
            label: "Base model",
            required: true,
            value: useDefault ? defaults.sft_model : (compatible[0] ?? ""),
            options: compatible.map((value) => ({ value, label: value })),
        },
        ...(gpu.length
            ? [
                  {
                      name: "instance_type",
                      label: "GPU",
                      value: "",
                      hint: "Choose a specific instance to prevent switching GPUs if capacity runs out.",
                      options: gpu,
                  },
              ]
            : []),
        {
            ...number("recipe.lora_rank", "LoRA rank", 16, 1, 128),
            advanced: false,
            hint:
                defaults && method === "sft"
                    ? "Faraday merges the adapter into the model for inference. You can download both."
                    : "A smaller rank trains fewer parameters.",
        },
        {
            ...number(
                "recipe.max_steps",
                "Training steps",
                useDefault ? defaults.sft_steps : 64,
                1,
                10000,
            ),
            advanced: false,
        },
        {
            ...number(
                "recipe.sample_every_steps",
                "Check progress every (steps)",
                0,
                0,
                9999,
            ),
            advanced: false,
            hint: "Use the same development prompts up to 8 times before the final step. Set 0 to skip. Check the run before starting.",
        },
        {
            name: "reward_model",
            label: "Reward model",
            required: true,
            value: "",
            options: [{ value: "", label: "Choose a reward model" }],
        },
        {
            name: "feedback_origin",
            label: "Preference source",
            required: true,
            value:
                catalog.synthetic_only || catalog.customer_sft_only
                    ? "synthetic"
                    : "",
            options: [
                ...(catalog.synthetic_only || catalog.customer_sft_only
                    ? []
                    : [
                          { value: "", label: "Choose preference source" },
                          {
                              value: "human",
                              label: "Human-reviewed preferences",
                          },
                      ]),
                { value: "synthetic", label: "Synthetic preferences" },
            ],
        },
        {
            name: "feedback_ref",
            label: "Review evidence",
            required: true,
            maxLength: 1000,
            hint: "A reference establishing where the preferences came from.",
        },
        {
            name: "max_training_usd",
            label: "Training compute allowance (USD)",
            required: true,
            pattern: money,
            value: managedCost(
                rate.hourly_usd,
                trainingTime + cleanup,
                rate.run_overhead_usd,
            ),
        },
        {
            name: "max_serving_usd",
            label: "Evaluation + serving compute allowance (USD)",
            required: true,
            pattern: money,
            value: managedCost(rate.hourly_usd, servingTime + cleanup),
        },
        number("recipe.max_length", "Sequence length", 2048, 16, 32768),
        number(
            "recipe.learning_rate",
            "Learning rate",
            managedLearningRate(method),
            0.000001,
            0.01,
            "any",
        ),
        number("recipe.batch_size", "Batch size", 1, 1, 32),
        number(
            "recipe.gradient_accumulation_steps",
            "Gradient accumulation",
            2,
            1,
            128,
        ),
        number("recipe.num_generations", "RL generations per prompt", 2, 2, 16),
        number(
            "recipe.max_completion_length",
            "RL completion tokens",
            256,
            1,
            8192,
        ),
        number(
            "recipe.kl_beta",
            "RL reference penalty",
            0.04,
            0.000001,
            1,
            "any",
        ),
        {
            name: "evaluation.metric",
            label: "Evaluation metric",
            required: true,
            value: defaults?.metric ?? "exact_match",
            advanced: true,
            options: [
                { value: "exact_match", label: "Exact match" },
                { value: "contains", label: "Contains expected answer" },
                { value: "json_match", label: "JSON match" },
            ],
        },
        number(
            "evaluation.min_score",
            "Required evaluation score (0–1)",
            0.9,
            0,
            1,
            0.01,
        ),
        number(
            "evaluation.max_samples",
            "Maximum held-out examples",
            100,
            1,
            1000,
        ),
        number(
            "evaluation.max_tokens",
            "Evaluation output tokens",
            256,
            1,
            8192,
        ),
        number(
            "evaluation.request_timeout_seconds",
            "Evaluation request timeout (seconds)",
            30,
            1,
            120,
        ),
        number(
            "training_timeout_seconds",
            "Training time limit (seconds)",
            trainingTime,
            1,
            maxTraining,
        ),
        number(
            "serving_seconds",
            "Evaluation + serving time limit (seconds)",
            servingTime,
            1,
            maxServing,
        ),
        number(
            "serving_requests",
            catalog.save_after_evaluation
                ? "Inference requests (0 stops the GPU after tests)"
                : "Inference request allowance",
            Math.min(
                defaults?.serving_requests ?? 5,
                catalog.inference_allowance?.remaining_requests || 5,
            ),
            catalog.save_after_evaluation ? 0 : 1,
            10000,
        ),
    ];
}

// A section may ignore the values; `never` accepts a component without props too.
type Section = Component<never>;

/** A form section that mounts `load`'s component with the live values and `studio`. */
function section(studio: Studio, load: () => Promise<{ default: Section }>) {
    type Props = { values: FormValues };
    return componentSection(
        load as () => Promise<{ default: Component<Props> }>,
        {
            context: studioContext(studio),
            props: (values) => ({
                get values() {
                    return values();
                },
            }),
        },
    );
}

/** The dataset and base model a GRPO run's reward model must match. */
function rewardScope(
    values: FormValues,
    draft: LearningDraft | null,
): [string, string] {
    return [
        String(draft?.spec.source?.id || values.source || ""),
        String(draft?.spec.model_choice || values.model || ""),
    ];
}

/**
 * Follows the method: the base models that support it, and only its inputs. GRPO shows
 * the reward models trained on the same dataset and base model; a reward model shows its
 * preference source and hides evaluation and serving.
 */
export function runFormUpdate(
    catalog: ManagedCatalog,
    draft: LearningDraft | null,
): FieldUpdate {
    return (values) => {
        const method = runFormMethod(values, draft);
        const patches: Record<string, FieldPatch> = {};
        const show = (names: string[], visible: boolean) => {
            for (const name of names)
                patches[name] = { hidden: !visible, disabled: !visible };
        };
        show(["recipe.sample_every_steps"], method === "sft");
        show(grpoFields, method === "grpo");
        show(rewardFields, method === "reward");
        show(servingFields, method !== "reward");
        if (!draft)
            patches.model = {
                options: compatibleModels(catalog, method).map((value) => ({
                    value,
                    label: value,
                })),
            };
        if (method === "grpo") {
            const options = managedRewards(
                catalog,
                ...rewardScope(values, draft),
            );
            patches.reward_model = {
                ...patches.reward_model,
                options: [
                    {
                        value: "",
                        label: options.length
                            ? "Choose a reward model"
                            : "Train a reward model on this dataset first",
                    },
                    ...options,
                ],
            };
        }
        if (draft)
            patches.draft_status = {
                label:
                    values[draftReadyKey] === "ready"
                        ? ""
                        : String(values[draftReadyKey] ?? ""),
                hidden: values[draftReadyKey] === "ready",
            };
        return patches;
    };
}

/** Keeps the selected reward model when it still fits, else picks the only one. */
function chooseReward(
    catalog: ManagedCatalog,
    values: FormValues,
    draft: LearningDraft | null,
): void {
    if (runFormMethod(values, draft) !== "grpo") return;
    const options = managedRewards(catalog, ...rewardScope(values, draft));
    const previous = values.reward_model;
    if (!options.some((o) => o.value === previous))
        values.reward_model = options.length === 1 ? options[0].value : "";
}

interface DraftReadiness {
    digest?: string;
    ready?: boolean;
    blockers?: string[];
}

const message = (error: unknown) =>
    error instanceof Error ? error.message : String(error);

/**
 * Opens the training run form with the loaded catalog. A draft's run takes its data,
 * model, method and step count from the reviewed draft and starts only once the draft is
 * confirmed unchanged and ready. Submitting keeps an interrupted request pending in
 * Training; a confirmed run opens. Returns false when nothing opened: not connected, a
 * submission is pending (Training opens to check it) or no dataset is prepared (Data
 * opens). Throws when compute is unavailable or no base model supports a method.
 */
export function openManagedRunForm(
    studio: Studio,
    options: ManagedRunFormOptions = {},
): boolean {
    if (!studio.requireConnection()) return false;
    const draft = options.draft ?? null;
    if (studio.managed.pending) {
        studio.managed.tab = "runs";
        studio.notify(
            "Check your last submission before starting another run.",
        );
        if (studio.page !== "training") void goTo("/(app)/training");
        return false;
    }
    const catalog = studio.managed.catalog;
    if (catalog?.inference_budget_unavailable)
        throw new Error(
            "Request budget needs review. Check active runs in Training.",
        );
    if (!catalog?.available)
        throw new Error(
            catalog?.reason ||
                "Managed compute is unavailable. Save a learning draft while your operator connects it.",
        );
    if (!managedModelOptions(catalog).length)
        throw new Error(
            "No base models have a supported managed training method. Ask your operator to register one.",
        );
    const datasets = runFormDatasets(studio, catalog);
    if (!draft && !datasets.length) {
        void goTo("/(app)/data");
        studio.notify("Prepare a dataset before starting training.");
        return false;
    }
    const epoch = studio.epoch;
    const profile = trainingProfile(catalog);
    const id = crypto.randomUUID();
    const reward =
        options.rewardRunId && !draft
            ? catalog.reward_models?.find(
                  (r) => r.run_id === options.rewardRunId,
              )
            : undefined;
    const data = reward && datasets.find((d) => d.id === reward.dataset);
    const base = reward?.models?.find((m) =>
        compatibleModels(catalog, "grpo").includes(m),
    );
    if (options.rewardRunId && (!reward || !data || !base)) {
        throw new Error(
            "Refresh Training to check the reward model, dataset and GRPO availability.",
        );
    }
    let method: string =
        draft?.spec.method ||
        (reward ? "grpo" : managedObjectives(catalog)[0]) ||
        "sft";
    const all = runFormFields(catalog, datasets, method);
    const fields: FieldSpec[] = draft
        ? [
              {
                  name: "draft_status",
                  type: "note",
                  label: "",
                  live: true,
              },
              ...all.filter((f) => !boundFields.has(f.name)),
          ]
        : all;
    const update = runFormUpdate(catalog, draft);
    // Keep the latest preview state separate from edits that invalidate it.
    const review = new FormState({ blocked: false, reviewed: false });
    const needsPreview = (values: FormValues) =>
        !review.values.reviewed &&
        (Boolean(catalog.compute_rate?.gpu_rates) ||
            (catalog.execution === "kubernetes" && !!catalog.compute_rate) ||
            (runFormMethod(values, draft) === "sft" &&
                Number(values["recipe.sample_every_steps"]) > 0));
    let reviewedVersion: string | undefined;
    let capacityRetry: string | undefined;
    const setReview = (
        blocked: boolean,
        version?: string,
        retryUsd?: string,
    ) => {
        capacityRetry = retryUsd;
        review.values.blocked = blocked;
        review.values.reviewed = Boolean(version);
        reviewedVersion = version;
    };
    const state = new FormState();
    state.seed(fields);
    const values = state.values;
    if (reward && data && base) {
        values.source = data.id;
        values.model = base;
        values.reward_model = reward.name;
        values.name = "feedback-policy";
        if (data.metric && evaluationMetrics.has(data.metric))
            values["evaluation.metric"] = data.metric;
    }
    if (draft) values[draftReadyKey] = "Checking this draft…";
    chooseReward(catalog, values, draft);

    const current = () =>
        epoch === studio.epoch && studio.connected && studio.form === request;

    const request: FormRequest = {
        title: draft ? "Review training run" : "New training run",
        description: catalog.customer_compute
            ? displayAccount(catalog.customer_compute)
            : draft
              ? "Set the budget, then start training."
              : "Choose a method and train a LoRA adapter.",
        fields,
        state,
        update,
        submitLabel: "Start run",
        canSubmit: (live) =>
            !review.values.blocked &&
            !needsPreview(live) &&
            (!draft || live[draftReadyKey] === "ready") &&
            !runFormBudget(catalog, live, runFormMethod(live, draft))?.problem,
        onChange: (name, live) => {
            if (name === "recipe.method" && !draft) {
                const next = String(live["recipe.method"] ?? "");
                if (
                    Number(live["recipe.learning_rate"]) ===
                    managedLearningRate(method)
                )
                    live["recipe.learning_rate"] = managedLearningRate(next);
                const allowed = compatibleModels(catalog, next);
                if (!allowed.includes(String(live.model)))
                    live.model = allowed[0] ?? "";
                method = next;
            }
            if (name === "source" && !draft) {
                const metric = datasets.find(
                    (d) => d.id === live.source,
                )?.metric;
                if (metric && evaluationMetrics.has(metric))
                    live["evaluation.metric"] = metric;
            }
            chooseReward(catalog, live, draft);
        },
        onSubmit: async (submitted) => {
            if (epoch !== studio.epoch || !studio.connected)
                throw new Error("The connection changed. Reopen the run form.");
            if (review.values.blocked || needsPreview(state.values))
                throw new Error("Check the run again before starting.");
            const run = await submitManagedRun(
                studio,
                {
                    ...managedRunRequest(submitted, id, draft),
                    ...(capacityRetry
                        ? { capacity_retry_usd: capacityRetry }
                        : {}),
                },
                runPath(draft),
                profile,
                reviewedVersion,
            );
            if (epoch !== studio.epoch || !studio.connected) return;
            if (run) openManagedRun(studio, run);
            else
                studio.notify(
                    "Submission interrupted. Check its status before starting another run.",
                    true,
                );
        },
        before: draft
            ? section(studio, () => import("./run-draft-summary.svelte"))
            : undefined,
        after: section(studio, () => import("./run-form-summary.svelte")),
    };
    contexts.set(request, {
        id,
        epoch,
        catalog,
        draft,
        fields,
        update,
        setReview,
    });
    if (!studio.openForm(request)) return false;
    if (draft) {
        studio
            .api<DraftReadiness>(runPath(draft))
            .then((readiness) => {
                if (!current()) return;
                values[draftReadyKey] =
                    readiness?.digest !== draft.digest
                        ? "This draft changed. Reopen it before starting a run."
                        : !readiness.ready
                          ? (readiness.blockers ?? []).join(". ") ||
                            "This draft is not ready for a run."
                          : "ready";
            })
            .catch((error: unknown) => {
                if (current()) values[draftReadyKey] = message(error);
            });
    }
    return true;
}

/** The managed method labels, for the run form's draft summary. */
export function runFormMethodLabel(method: string): string {
    return Object.hasOwn(managedMethodLabels, method)
        ? managedMethodLabels[method as ManagedMethod]
        : method;
}
