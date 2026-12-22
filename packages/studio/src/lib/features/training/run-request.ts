import type { FieldValues } from "#lib/forms/index.ts";
import {
    isManagedMethod,
    managedMethodLabels,
    type ManagedMethod,
} from "./managed.ts";
import type {
    LearningDraft,
    ManagedCatalog,
    ManagedCatalogModel,
    ManagedRewardModel,
    ManagedSubmission,
} from "./types.ts";

const managedMethodNames = Object.keys(managedMethodLabels) as ManagedMethod[];

export function isCatalogModel(model: unknown): model is ManagedCatalogModel {
    const m = model as Partial<ManagedCatalogModel> | null;
    return (
        typeof m === "object" &&
        m !== null &&
        typeof m.name === "string" &&
        Array.isArray(m.methods)
    );
}

/** Chat base models offering at least one managed run method. */
export function managedModelOptions(
    catalog: Pick<ManagedCatalog, "models">,
): ManagedCatalogModel[] {
    return catalog.models
        .filter(isCatalogModel)
        .filter(
            (m) => m.kind === "causal-lm" && m.methods.some(isManagedMethod),
        );
}

/** The managed run methods `model` supports, in the catalog's order. */
export function managedAllowedMethods(
    catalog: Pick<ManagedCatalog, "models">,
    model: string,
): ManagedMethod[] {
    return (
        managedModelOptions(catalog).find((m) => m.name === model)?.methods ??
        []
    ).filter(isManagedMethod);
}

/** The managed run methods some chat base model supports, in the run form's order. */
export function managedObjectives(
    catalog: Pick<ManagedCatalog, "models">,
): ManagedMethod[] {
    const models = managedModelOptions(catalog);
    return managedMethodNames.filter((method) =>
        models.some((m) => m.methods.includes(method)),
    );
}

/** Names of the chat base models that support `method`. */
export function compatibleModels(
    catalog: Pick<ManagedCatalog, "models">,
    method: string,
): string[] {
    return managedModelOptions(catalog)
        .filter((m) => m.methods.includes(method))
        .map((m) => m.name);
}

/** The run form's default learning rate for `method`. */
export function managedLearningRate(method: unknown): number {
    return method === "dpo" || method === "reward"
        ? 0.00005
        : method === "grpo"
          ? 0.000005
          : 0.0002;
}

/**
 * The reward models a GRPO run on `dataset` and base `model` can use, as select options.
 * A trained one is labelled with its feedback origin and the start of its run ID.
 */
export function managedRewards(
    catalog: Pick<ManagedCatalog, "models" | "reward_models">,
    dataset: string,
    model: string,
): { value: string; label: string }[] {
    const rewards: ManagedRewardModel[] =
        catalog.reward_models ??
        (catalog.models.filter(
            (m) =>
                isCatalogModel(m) &&
                (m as ManagedCatalogModel).kind === "reward-model",
        ) as ManagedRewardModel[]);
    return rewards
        .filter(
            (r) =>
                (!r.dataset || r.dataset === dataset) &&
                (!r.models || r.models.includes(model)),
        )
        .map((r) => ({
            value: r.name,
            label: r.run_id
                ? `${r.label} · ${r.feedback_origin} · ${r.run_id.slice(0, 8)}`
                : r.name,
        }));
}

/** The body of `POST /v1/managed-runs`, or of a draft's run without its bound fields. */
export interface ManagedRunBody extends ManagedSubmission {
    name?: unknown;
    source?: { kind: "datasets"; id: unknown };
    model?: unknown;
    instance_type?: string;
    recipe: Record<string, unknown>;
    evaluation: Record<string, unknown>;
    max_training_usd: string;
    max_serving_usd: string;
    training_timeout_seconds: unknown;
    serving_seconds: unknown;
    serving_requests: unknown;
    reward_model?: unknown;
    feedback_origin?: unknown;
    feedback_ref?: unknown;
    /** Sent for a draft's run: the reviewed draft revision the run must use. */
    expected_digest?: string;
}

/**
 * The run request from the run form's values, where "recipe.*" and "evaluation.*" are
 * nested. Only the chosen method's inputs are sent: the reward model for GRPO, and the
 * feedback origin and evidence for a reward model. A reward model has no evaluation or
 * serving stage, so it sends no evaluation, a zero serving allowance and the minimum
 * serving limits. For a draft's run, the method comes
 * from the draft, and the name, data, model, method and step count are left out, as the
 * server takes them from the reviewed draft that `expected_digest` names.
 */
export function managedRunRequest(
    values: FieldValues,
    id: string,
    draft: Pick<LearningDraft, "digest" | "spec"> | null = null,
): ManagedRunBody {
    const method = draft ? draft.spec.method : values["recipe.method"];
    const recipe: Record<string, unknown> = {};
    const evaluation: Record<string, unknown> = {};
    for (const [key, value] of Object.entries(values)) {
        if (key.startsWith("recipe.")) recipe[key.slice(7)] = value;
        if (key.startsWith("evaluation.")) evaluation[key.slice(11)] = value;
    }
    if (method !== "sft" || !recipe.sample_every_steps)
        delete recipe.sample_every_steps;
    if (draft) {
        delete recipe.method;
        delete recipe.max_steps;
    }
    const result: ManagedRunBody = {
        id,
        ...(typeof values.instance_type === "string" && values.instance_type
            ? { instance_type: values.instance_type }
            : {}),
        ...(draft
            ? {}
            : {
                  name: values.name,
                  source: { kind: "datasets" as const, id: values.source },
                  model: values.model,
              }),
        recipe,
        evaluation,
        max_training_usd: String(values.max_training_usd),
        max_serving_usd: String(values.max_serving_usd),
        training_timeout_seconds: values.training_timeout_seconds,
        serving_seconds: values.serving_seconds,
        serving_requests: values.serving_requests,
    };
    if (method === "grpo") result.reward_model = values.reward_model;
    if (method === "reward") {
        result.max_serving_usd = "0";
        result.serving_seconds = 1;
        result.serving_requests = 1;
        result.evaluation = {};
        result.feedback_origin = values.feedback_origin;
        result.feedback_ref = values.feedback_ref;
    }
    if (draft) result.expected_digest = draft.digest;
    return result;
}
