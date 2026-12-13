import type { ClusterProfile } from "#lib/features/deployment/types.ts";
import type { Harness } from "#lib/test/studio-harness.ts";
import type { PlanFormSource } from "../plan-fields.ts";
import type { Plan, TrainingInputs } from "../types.ts";

export const digest = "d".repeat(64);

/** A saved plan. `overrides.spec` replaces the spec's fields one by one. */
export function plan(
    overrides: Partial<Omit<Plan, "spec">> & {
        spec?: Partial<Plan["spec"]>;
    } = {},
): Plan {
    const { spec, ...rest } = overrides;
    return {
        id: "9a7e000001ab",
        created_at: "2026-12-01T10:00:00+00:00",
        namespace: "faraday-synthetic-support",
        target_context: "kind-faraday",
        digest,
        endpoint: null,
        status: "draft",
        manifests: [{ kind: "Namespace" }, { kind: "Job" }],
        ...rest,
        spec: {
            kind: "training",
            name: "support-tune",
            tenant: "synthetic",
            image: `registry/train@sha256:${"a".repeat(64)}`,
            timeout_seconds: 7200,
            ...spec,
        },
    };
}

export function profile(
    overrides: Partial<ClusterProfile["content"]> = {},
    id = "pr0f11e0001",
): ClusterProfile {
    return {
        id,
        content: {
            context: "kind-faraday",
            name: "gpu-pool",
            storage_class: "fast-ssd",
            training_image: `registry/train@sha256:${"b".repeat(64)}`,
            evaluation_image: `registry/eval@sha256:${"c".repeat(64)}`,
            serving_image: `registry/serve@sha256:${"e".repeat(64)}`,
            ...overrides,
        },
    };
}

const text = (extra: Record<string, unknown> = {}) => ({
    type: "string",
    ...extra,
});
const optional = (inner: Record<string, unknown>, extra = {}) => ({
    anyOf: [inner, { type: "null" }],
    ...extra,
});

/** The plan and Resources schemas, shaped as Pydantic writes them. */
export function schemas(): Record<string, unknown> {
    return {
        TrainingSpec: {
            properties: {
                kind: text({ default: "training" }),
                tenant: text(),
                name: text({
                    title: "Name",
                    pattern: "^[a-z0-9-]+$",
                    maxLength: 20,
                }),
                method: text({
                    enum: ["sft", "dpo", "grpo", "grpo_env", "reward"],
                    default: "sft",
                }),
                image: text(),
                base_model_pvc: text(),
                base_model_path: text(),
                dataset_pvc: text(),
                dataset_path: text(),
                dataset_sha256: text(),
                output_pvc: text(),
                max_steps: { type: "integer", minimum: 1, default: 100 },
                learning_rate: optional(
                    { type: "number", exclusiveMinimum: 0 },
                    { default: 0.0002 },
                ),
                reward_model_pvc: optional(text()),
                reward_model_path: optional(text()),
                num_generations: { type: "integer", minimum: 2, default: 4 },
                feedback_origin: optional(
                    text({ enum: ["human", "synthetic"] }),
                ),
                timeout_seconds: {
                    type: "integer",
                    minimum: 60,
                    maximum: 86400,
                    default: 3600,
                },
                resources: { default: { cpu_millis: 6000 } },
                compute_budget: optional({ type: "object" }),
            },
            required: ["name", "image", "dataset_path"],
        },
        EvaluationSpec: {
            properties: {
                kind: text(),
                tenant: text(),
                name: text(),
                image: text(),
                target_namespace: text(),
                target_service: text(),
                served_model_name: text(),
                dataset_path: text(),
                dataset_sha256: text(),
                metric: text({ enum: ["exact", "contains"], default: "exact" }),
                min_score: {
                    type: "number",
                    minimum: 0,
                    maximum: 1,
                    default: 0.8,
                },
                resources: {},
            },
            required: ["name", "image"],
        },
        ModelSpec: {
            properties: {
                kind: text(),
                tenant: text(),
                name: text(),
                image: text(),
                model_pvc: text(),
                model_path: text(),
                api_key_secret: text(),
                served_model_name: text(),
                tool_call_parser: optional(
                    text({ enum: ["hermes", "llama3_json"] }),
                ),
                resources: {},
            },
            required: ["name", "image", "model_path"],
        },
        Resources: {
            properties: {
                cpu_millis: {
                    type: "integer",
                    title: "Cpu Millis",
                    minimum: 100,
                    maximum: 64000,
                },
                memory_mib: { type: "integer", minimum: 128 },
                ephemeral_storage_mib: { type: "integer", minimum: 64 },
            },
        },
    };
}

/** What a plan form reads: datasets, workflow environments, setups and plans. */
export function source(
    overrides: Partial<PlanFormSource> = {},
): PlanFormSource {
    return {
        schemas: schemas(),
        workspace: {
            tenant: "synthetic",
            cluster_context: "kind-faraday",
            artifacts: [
                {
                    kind: "datasets",
                    id: "da7a5e70001",
                    name: "support",
                    counts: { train: 12 },
                },
                { kind: "models", id: "m0de1", name: "base", counts: {} },
            ],
        },
        environments: {
            items: [
                {
                    id: "e9v1r0n0001",
                    name: "triage-flow",
                    counts: { train: 3 },
                },
            ],
        },
        profiles: [],
        plans: [],
        ...overrides,
    };
}

export function trainingInputs(
    overrides: Partial<TrainingInputs> = {},
): TrainingInputs {
    return {
        plan_id: "9a7e000001ab",
        plan_digest: digest,
        filename: "train.sft.jsonl",
        source: { counts: { train: 1200 }, evidence_kind: "customer" },
        training_bytes: 4096,
        model_sha256: "f".repeat(64),
        volumes: [
            { role: "base_model", pvc: "base-model", path: "/models/base" },
            {
                role: "dataset",
                pvc: "dataset",
                path: "/datasets/train.sft.jsonl",
            },
        ],
        ...overrides,
    };
}

/** The JSON body of the last request to `path` that sent one. */
export function sent(h: Harness, path: string): unknown {
    const call = h.calls.findLast(
        (c) => c.path === path && c.options.body !== undefined,
    );
    if (!call) throw new Error(`No request to ${path}`);
    return JSON.parse(String(call.options.body));
}

export const requested = (h: Harness, path: string) =>
    h.calls.some((c) => c.path === path);
