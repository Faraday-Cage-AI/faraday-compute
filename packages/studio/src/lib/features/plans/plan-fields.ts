import type { ClusterProfile } from "#lib/features/deployment/types.ts";
import {
    isWorkflowMethod,
    trainingMethod,
    trainingMethodOptions,
} from "#lib/features/training/methods.ts";
import { short } from "#lib/format/index.ts";
import type {
    FieldOption,
    FieldPatch,
    FieldSpec,
    FieldValues,
    FormValue,
    FormValues,
} from "#lib/forms/index.ts";
import type { Plan, PlanKind } from "./types.ts";

/** A property of an OpenAPI component schema, as Pydantic writes them. */
export interface SchemaProperty {
    type?: string;
    title?: string;
    enum?: string[];
    default?: unknown;
    pattern?: string;
    minimum?: number;
    exclusiveMinimum?: number;
    maximum?: number;
    maxLength?: number;
    anyOf?: SchemaProperty[];
    [key: string]: unknown;
}

export interface ObjectSchema {
    properties: Record<string, SchemaProperty>;
    required?: string[];
    [key: string]: unknown;
}

/** The learning draft a "Connect compute" form turns into a job plan. */
export interface LearningDraftForPlan {
    id: string;
    digest: string;
    revision: number;
    spec: {
        name: string;
        model_choice?: string | null;
        [key: string]: unknown;
    };
    source: {
        name: string;
        file: string;
        counts: { train: number; [key: string]: number };
        [key: string]: unknown;
    };
}

/** The loaded records a plan form reads its choices from. A Studio satisfies it. */
export interface PlanFormSource {
    schemas: Record<string, unknown>;
    workspace: {
        tenant: string;
        artifacts?: Record<string, unknown>[];
        [key: string]: unknown;
    } | null;
    environments: { items: Record<string, unknown>[] };
    profiles: readonly ClusterProfile[];
    plans: readonly Plan[];
}

export interface PlanFieldOptions {
    method?: string;
    datasetId?: string;
    learningDraft?: LearningDraftForPlan | null;
}

export const schemaNames: Record<PlanKind, string> = {
    model: "ModelSpec",
    training: "TrainingSpec",
    evaluation: "EvaluationSpec",
};

export const missingSchema = "Refresh the workspace to load the plan schema.";

export const planLabels: Record<string, string> = {
    reward_model_pvc: "Reward model volume",
    reward_model_path: "Reward model path",
    reward_model_sha256: "Reward manifest SHA-256",
    feedback_origin: "Preference origin",
    feedback_ref: "Preference review reference",
    num_generations: "Answers per prompt",
    max_completion_length: "Maximum answer tokens",
    kl_beta: "KL penalty",
    image: "Container image",
    name: "Plan name",
    target_namespace: "Target namespace",
    target_service: "Target service",
    served_model_name: "Served model name",
    dataset_pvc: "Dataset volume (PVC)",
    dataset_path: "Dataset path",
    dataset_sha256: "Dataset SHA-256",
    api_key_secret: "API key Secret",
    metric: "Scoring metric",
    min_score: "Minimum score",
    max_samples: "Maximum samples",
    max_tokens: "Maximum output tokens",
    request_timeout_seconds: "Request timeout (seconds)",
    timeout_seconds: "Job timeout (seconds)",
    cleanup_after_seconds: "Cleanup delay (seconds)",
    model_path: "Model path",
    model_pvc: "Model volume (PVC)",
    gpu_count: "GPU count",
    max_model_len: "Context length",
    tool_call_parser: "Native tool parser",
    method: "Training method",
    base_model_pvc: "Base model volume (PVC)",
    base_model_path: "Base model path",
    base_model_sha256: "Base model snapshot SHA-256",
    output_pvc: "Output volume (PVC)",
    max_steps: "Maximum training steps",
    max_length: "Sequence length",
    lora_rank: "LoRA rank",
    learning_rate: "Learning rate",
    batch_size: "Batch size",
    gradient_accumulation_steps: "Gradient accumulation steps",
    cpu_millis: "CPU (millicores)",
    memory_mib: "Memory (MiB)",
    ephemeral_storage_mib: "Ephemeral storage (MiB)",
};

/** Form fields that only fill other fields and are never sent. */
export const helperFields = [
    "existing_model",
    "prepared_dataset",
    "compute_setup",
] as const;

/** Fields a learning draft already fixes, so its "Connect compute" form leaves them out. */
export const learningDraftFixed = [
    "name",
    "method",
    "dataset_path",
    "dataset_sha256",
    "max_steps",
];

const mainFields = ["name", "method", "min_score", "metric", "max_steps"];

/** Training fields that apply to some methods only. */
export const methodFields: Record<string, (method: string) => boolean> = {
    reward_model_pvc: (m) => m === "grpo",
    reward_model_path: (m) => m === "grpo",
    reward_model_sha256: (m) => m === "grpo",
    num_generations: (m) => m === "grpo" || m === "grpo_env",
    max_completion_length: (m) => m === "grpo" || m === "grpo_env",
    kl_beta: (m) => m === "grpo" || m === "grpo_env",
    feedback_origin: (m) => m === "reward",
    feedback_ref: (m) => m === "reward",
};

const record = (value: unknown): Record<string, unknown> =>
    typeof value === "object" && value !== null
        ? (value as Record<string, unknown>)
        : {};

function objectSchema(value: unknown): ObjectSchema | null {
    const schema = record(value);
    return typeof schema.properties === "object" && schema.properties !== null
        ? (schema as ObjectSchema)
        : null;
}

/** The plan schema for `kind`, or a "refresh" error when it has not loaded. */
export function planSchema(
    schemas: Record<string, unknown>,
    kind: PlanKind,
): ObjectSchema {
    const schema = objectSchema(schemas[schemaNames[kind]]);
    if (!schema) throw new Error(missingSchema);
    return schema;
}

/** A prepared dataset or workflow environment a plan can train or evaluate on. */
export interface PreparedDataset {
    id: string;
    label: string;
    environment: boolean;
}

/** The workspace's datasets, then its workflow environments. */
export function preparedDatasets(source: PlanFormSource): PreparedDataset[] {
    const item = (a: Record<string, unknown>, environment: boolean) => ({
        id: String(a.id),
        label: `${a.name} · ${record(a.counts).train} training examples`,
        environment,
    });
    return [
        ...(source.workspace?.artifacts ?? [])
            .filter((a) => a.kind === "datasets")
            .map((a) => item(a, false)),
        ...source.environments.items.map((a) => item(a, true)),
    ];
}

export const plansOf = (plans: readonly Plan[], kind: PlanKind) =>
    plans.filter((p) => p.spec.kind === kind);

/** Profiles saved for the workspace's own cluster context. */
export function contextProfiles(source: PlanFormSource): ClusterProfile[] {
    const context = source.workspace?.cluster_context;
    return source.profiles.filter((p) => p.content.context === context);
}

const resourceDefaults: Record<PlanKind, Record<string, number>> = {
    model: { cpu_millis: 4000, memory_mib: 16384, ephemeral_storage_mib: 1024 },
    training: {
        cpu_millis: 4000,
        memory_mib: 32768,
        ephemeral_storage_mib: 8192,
    },
    evaluation: {
        cpu_millis: 1000,
        memory_mib: 1024,
        ephemeral_storage_mib: 1024,
    },
};

function placeholder(key: string, kind: PlanKind): string | undefined {
    if (key === "image") return "registry/image@sha256:…";
    if (!key.endsWith("_path")) return undefined;
    if (key.includes("model")) return "/models/model";
    return kind === "evaluation"
        ? "/datasets/test.eval.jsonl"
        : "/datasets/train.sft.jsonl";
}

const hints: Record<string, string> = {
    image: "Use a real image pinned by its SHA-256 digest.",
    base_model_sha256:
        "Run faraday train inspect-model on your local model. Pin its hash to verify every file before training.",
    dataset_sha256: "Hash of the exact dataset file mounted in the cluster.",
    api_key_secret:
        "Name of an existing Kubernetes Secret. Do not enter the credential here.",
    tool_call_parser:
        "Choose the parser supported by this model and template. Qwen2.5 uses hermes.",
};

function propertyOptions(
    key: string,
    s: SchemaProperty,
): readonly FieldOption[] | undefined {
    if (key === "method")
        return trainingMethodOptions.map((item) => ({
            value: item.method,
            label: item.title,
        }));
    if (key === "feedback_origin")
        return [
            { value: "", label: "Choose preference origin" },
            { value: "human", label: "Reviewed human preferences" },
            { value: "synthetic", label: "Synthetic preferences" },
        ];
    if (key === "tool_call_parser")
        return [
            { value: "", label: "Text only" },
            ...(s.enum ?? []).map((value) => ({ value, label: value })),
        ];
    return s.enum;
}

/** The fields generated from the plan schema and the Resources schema. */
export function schemaFields(
    schemas: Record<string, unknown>,
    kind: PlanKind,
    { method = "sft", learningDraft = false } = {},
): FieldSpec[] {
    const schema = planSchema(schemas, kind);
    const resources = objectSchema(schemas.Resources);
    if (!resources) throw new Error(missingSchema);
    const fields: FieldSpec[] = [];
    for (const [key, property] of Object.entries(schema.properties)) {
        if (["kind", "tenant", "resources", "compute_budget"].includes(key))
            continue;
        if (learningDraft && learningDraftFixed.includes(key)) continue;
        const s: SchemaProperty = property.anyOf
            ? {
                  ...property,
                  ...property.anyOf.find((item) => item.type !== "null"),
              }
            : property;
        const numeric = s.type === "integer" || s.type === "number";
        fields.push({
            name: key,
            label: planLabels[key] || s.title || key,
            required: (schema.required ?? []).includes(key),
            type: numeric ? "number" : "text",
            options: propertyOptions(key, s),
            value:
                key === "method"
                    ? method
                    : ((s.default ?? "") as FieldSpec["value"]),
            pattern: s.pattern,
            min:
                s.minimum ??
                (s.exclusiveMinimum !== undefined
                    ? s.exclusiveMinimum + 0.000001
                    : undefined),
            max: s.maximum,
            step: numeric ? (s.type === "integer" ? 1 : "any") : undefined,
            maxLength: s.maxLength,
            advanced: !mainFields.includes(key),
            placeholder: placeholder(key, kind),
            hint: hints[key],
        });
    }
    const planned = record(record(schema.properties.resources).default);
    for (const [key, s] of Object.entries(resources.properties))
        fields.push({
            name: `resources.${key}`,
            label: planLabels[key] || s.title || key,
            type: "number",
            value: (planned[key] ?? resourceDefaults[kind][key]) as
                number | undefined,
            required: true,
            min: s.minimum,
            max: s.maximum,
            step: 1,
            advanced: true,
        });
    return fields;
}

/**
 * Every field of a new plan form: the training notes and budget, the helper choices
 * that fill other fields, then the schema fields. Throws when the schema has not loaded.
 */
export function planFields(
    source: PlanFormSource,
    kind: PlanKind,
    {
        method = "sft",
        datasetId = "",
        learningDraft = null,
    }: PlanFieldOptions = {},
): FieldSpec[] {
    planSchema(source.schemas, kind);
    const fields: FieldSpec[] = [];
    const draft = Boolean(learningDraft);
    if (kind === "training") {
        fields.push({
            name: "training_explanation",
            label: trainingMethod(method).text,
            type: "note",
            live: true,
        });
        if (learningDraft)
            fields.push(
                {
                    name: "learning_draft_summary",
                    label: `${learningDraft.spec.model_choice ?? ""} · ${learningDraft.source.name} · ${learningDraft.source.counts.train} training examples`,
                    type: "note",
                },
                {
                    name: "learning_draft_binding",
                    label: `Bound training file: ${learningDraft.source.file}. The data version and learning choices cannot change in this form. Model identity and cluster inputs still need verification.`,
                    type: "note",
                },
            );
        fields.push(
            {
                name: "compute_budget.max_compute_usd",
                required: draft,
                label: "Training compute budget ($)",
                type: "number",
                min: 0.01,
                step: "any",
                hint: "Required before submitting. Checked against the job deadline and GPU rate.",
            },
            {
                name: "compute_budget.gpu_hourly_usd",
                required: draft,
                label: "GPU rate per hour ($)",
                type: "number",
                min: 0.01,
                step: "any",
                advanced: true,
            },
            {
                name: "compute_budget.price_ref",
                required: draft,
                label: "GPU price source",
                advanced: true,
                hint: "Your quote or provider price reference. Storage and idle cluster costs are separate.",
            },
        );
    }
    const prepared = preparedDatasets(source);
    if (kind !== "model" && prepared.length && !draft)
        fields.push({
            name: "prepared_dataset",
            label: "Dataset",
            value: datasetId,
            options: [
                { value: "", label: "Choose a prepared dataset" },
                ...prepared.map((a) => ({ value: a.id, label: a.label })),
            ],
            hint: "Fills the file path and verified hash. Your operator stages this version on the compute volume.",
        });
    const reusable = plansOf(source.plans, kind);
    if (reusable.length || source.profiles.length)
        fields.push({
            name: "compute_setup",
            label: "Compute setup",
            options: [
                { value: "", label: "Configure a new setup" },
                ...contextProfiles(source).map((p) => ({
                    value: `profile:${p.id}`,
                    label: p.content.name,
                })),
                ...reusable.map((p) => ({
                    value: p.id,
                    label: `Reuse ${p.spec.name}`,
                })),
            ],
            hint: "Saved compute setups fill infrastructure settings. Inspect advanced settings before submitting.",
        });
    const serving = plansOf(source.plans, "model");
    if (kind === "evaluation" && serving.length)
        fields.push({
            name: "existing_model",
            label: "Use a serving plan",
            options: [
                { value: "", label: "Enter the target manually" },
                ...serving.map((p) => ({
                    value: p.id,
                    label: `${p.spec.name} · ${short(p.id)}`,
                })),
            ],
            hint: "Fills the target namespace, service and served model name.",
        });
    fields.push(
        ...schemaFields(source.schemas, kind, {
            method,
            learningDraft: draft,
        }),
    );
    return fields;
}

/** The training method the live values select, or `fixed` when the form has no method field. */
export function selectedMethod(values: FormValues, fixed = "sft"): string {
    const value = values.method;
    return typeof value === "string" && value ? value : fixed;
}

/**
 * Patches a training form for its method: the explanation, which prepared datasets fit
 * and which method-specific fields show. Hidden fields keep their values.
 */
export function trainingFieldUpdate(
    fields: readonly FieldSpec[],
    environmentIds: ReadonlySet<string>,
    fixedMethod = "sft",
) {
    const prepared = fields.find((f) => f.name === "prepared_dataset");
    const names = new Set(fields.map((f) => f.name));
    return (values: FormValues): Record<string, FieldPatch> => {
        const method = selectedMethod(values, fixedMethod);
        const patches: Record<string, FieldPatch> = {
            training_explanation: { label: trainingMethod(method).text },
        };
        if (prepared) {
            const workflow = isWorkflowMethod(method);
            patches.prepared_dataset = {
                options: (prepared.options ?? []).flatMap(
                    (option): FieldOption[] => {
                        if (typeof option === "string") return [option];
                        if (option.value === "")
                            return [
                                {
                                    value: "",
                                    label: workflow
                                        ? "Choose a workflow environment"
                                        : "Choose a prepared dataset",
                                },
                            ];
                        return !workflow ||
                            environmentIds.has(String(option.value))
                            ? [option]
                            : [];
                    },
                ),
            };
        }
        for (const [name, applies] of Object.entries(methodFields)) {
            if (!names.has(name)) continue;
            const active = applies(method);
            patches[name] = { hidden: !active, required: active };
        }
        return patches;
    };
}

/** The values a saved compute setup fills, for the fields the form has. */
export function profileFill(
    kind: PlanKind,
    profile: ClusterProfile["content"],
): Record<string, FormValue> {
    const image = {
        model: profile.serving_image,
        training: profile.training_image,
        evaluation: profile.evaluation_image,
    }[kind];
    return {
        image: image || "",
        base_model_pvc: "base-model",
        base_model_path: "/models/base",
        model_pvc: "model",
        model_path: "/models/model",
        dataset_pvc: "dataset",
        output_pvc: "trained-model",
        api_key_secret: "inference-key",
        reward_model_pvc: "reward-model",
        reward_model_path: "/rewards/model",
    };
}

const reusedKeys = [
    "image",
    "base_model_pvc",
    "base_model_path",
    "model_pvc",
    "model_path",
    "dataset_pvc",
    "output_pvc",
    "api_key_secret",
    "reward_model_pvc",
    "reward_model_path",
    "reward_model_sha256",
];

/** The infrastructure settings and resources an existing plan of the same kind fills. */
export function planReuseFill(plan: Plan): Record<string, FormValue> {
    const fill: Record<string, FormValue> = {};
    for (const key of reusedKeys) {
        const value = plan.spec[key];
        if (value) fill[key] = value as FormValue;
    }
    for (const [key, value] of Object.entries(record(plan.spec.resources)))
        fill[`resources.${key}`] = value as FormValue;
    return fill;
}

/** The evaluation target a serving plan fills. */
export function servingTargetFill(plan: Plan): Record<string, FormValue> {
    return {
        target_namespace: plan.namespace,
        target_service: plan.spec.name,
        served_model_name: (plan.spec.served_model_name ?? "") as FormValue,
    };
}

/** Writes `fill` into the values of the fields `names` includes. */
export function applyFill(
    values: FormValues,
    fill: Record<string, FormValue>,
    names: ReadonlySet<string>,
): void {
    for (const [key, value] of Object.entries(fill))
        if (names.has(key)) values[key] = value;
}

/** The "<file> is missing" message when a prepared dataset lacks the method's file. */
export function missingDatasetFile(file: string, method: string): string {
    return `${file} is missing. ${
        isWorkflowMethod(method)
            ? "Choose a workflow environment for this method."
            : method === "grpo"
              ? "Rebuild the dataset to export training-only prompts."
              : "Build with a rejected answer field to use preferences."
    }`;
}

/** The dataset file a plan of `kind` with `method` reads. */
export function datasetFile(kind: PlanKind, method: string): string {
    return kind === "evaluation"
        ? "test.eval.jsonl"
        : trainingMethod(method).file;
}

/**
 * The request body for `POST /v1/plans`: budget and resource fields nested, helper
 * fields dropped.
 */
export function planBody(
    kind: PlanKind,
    tenant: string,
    values: FieldValues,
): Record<string, unknown> {
    const resources: Record<string, unknown> = {};
    const body: Record<string, unknown> = { kind, tenant, resources };
    for (const [key, value] of Object.entries(values)) {
        if ((helperFields as readonly string[]).includes(key)) continue;
        if (key.startsWith("compute_budget.")) {
            const budget = (body.compute_budget ??= {}) as Record<
                string,
                unknown
            >;
            budget[key.split(".")[1]] = value;
        } else if (key.startsWith("resources."))
            resources[key.split(".")[1]] = value;
        else body[key] = value;
    }
    return body;
}

/** The request body for `POST /v1/training-drafts/{id}/plan`. */
export function learningDraftPlanRequest(
    draft: Pick<LearningDraftForPlan, "digest">,
    body: Record<string, unknown>,
): { expected_digest: string; setup: Record<string, unknown> } {
    const setup = { ...body };
    delete setup.kind;
    delete setup.tenant;
    return { expected_digest: draft.digest, setup };
}
