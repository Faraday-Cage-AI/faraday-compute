import { describe, expect, it } from "vitest";
import type { FieldSpec } from "#lib/forms/index.ts";
import {
    applyFill,
    contextProfiles,
    datasetFile,
    learningDraftPlanRequest,
    missingDatasetFile,
    missingSchema,
    planBody,
    planFields,
    planReuseFill,
    preparedDatasets,
    profileFill,
    schemaFields,
    servingTargetFill,
    trainingFieldUpdate,
    type LearningDraftForPlan,
} from "./plan-fields.ts";
import { plan, profile, schemas, source } from "./testing/fixtures.ts";

const byName = (fields: FieldSpec[]) =>
    Object.fromEntries(fields.map((f) => [f.name, f]));

const draft: LearningDraftForPlan = {
    id: "1ea4d4af7001",
    digest: "b".repeat(64),
    revision: 3,
    spec: { name: "support-learning", model_choice: "Qwen2.5-7B" },
    source: {
        name: "support",
        file: "train.sft.jsonl",
        counts: { train: 40 },
    },
};

describe("schemaFields", () => {
    it("labels, types and limits each schema property and skips the fixed ones", () => {
        const fields = byName(schemaFields(schemas(), "training"));

        expect(Object.keys(fields)).not.toContain("kind");
        expect(Object.keys(fields)).not.toContain("tenant");
        expect(Object.keys(fields)).not.toContain("resources");
        expect(Object.keys(fields)).not.toContain("compute_budget");
        expect(fields.name).toMatchObject({
            label: "Plan name",
            required: true,
            type: "text",
            pattern: "^[a-z0-9-]+$",
            maxLength: 20,
            advanced: false,
        });
        expect(fields.image).toMatchObject({
            label: "Container image",
            required: true,
            advanced: true,
            placeholder: "registry/image@sha256:…",
            hint: "Use a real image pinned by its SHA-256 digest.",
        });
        expect(fields.max_steps).toMatchObject({
            label: "Maximum training steps",
            type: "number",
            step: 1,
            min: 1,
            value: 100,
            advanced: false,
        });
        expect(fields.timeout_seconds).toMatchObject({ min: 60, max: 86400 });
        expect(fields.dataset_path.placeholder).toBe(
            "/datasets/train.sft.jsonl",
        );
        expect(fields.base_model_path.placeholder).toBe("/models/model");
    });

    it("reads nullable properties from their non-null branch", () => {
        const fields = byName(schemaFields(schemas(), "training"));

        expect(fields.learning_rate).toMatchObject({
            type: "number",
            step: "any",
            value: 0.0002,
            required: false,
        });
        expect(fields.learning_rate.min).toBeGreaterThan(0);
        expect(fields.learning_rate.min).toBeLessThan(0.00001);
        expect(fields.feedback_origin.options).toEqual([
            { value: "", label: "Choose preference origin" },
            { value: "human", label: "Reviewed human preferences" },
            { value: "synthetic", label: "Synthetic preferences" },
        ]);
    });

    it("offers the training methods by title and selects the given method", () => {
        const fields = byName(
            schemaFields(schemas(), "training", { method: "dpo" }),
        );

        expect(fields.method.value).toBe("dpo");
        expect(fields.method.label).toBe("Training method");
        expect(fields.method.options?.length).toBeGreaterThan(1);
        expect(fields.method.options?.[0]).toMatchObject({ value: "sft" });
    });

    it("offers text only before the model's tool parsers", () => {
        const fields = byName(schemaFields(schemas(), "model"));

        expect(fields.tool_call_parser.options).toEqual([
            { value: "", label: "Text only" },
            { value: "hermes", label: "hermes" },
            { value: "llama3_json", label: "llama3_json" },
        ]);
        expect(fields.model_path.placeholder).toBe("/models/model");
        expect(fields.api_key_secret.hint).toBe(
            "Name of an existing Kubernetes Secret. Do not enter the credential here.",
        );
    });

    it("adds required advanced resource fields with each kind's defaults", () => {
        const values = (kind: "model" | "training" | "evaluation") =>
            schemaFields(schemas(), kind)
                .filter((f) => f.name.startsWith("resources."))
                .map((f) => [f.name, f.value]);

        // The training schema plans 6000 millicores; the rest come from the kind.
        expect(values("training")).toEqual([
            ["resources.cpu_millis", 6000],
            ["resources.memory_mib", 32768],
            ["resources.ephemeral_storage_mib", 8192],
        ]);
        expect(values("model")).toEqual([
            ["resources.cpu_millis", 4000],
            ["resources.memory_mib", 16384],
            ["resources.ephemeral_storage_mib", 1024],
        ]);
        expect(values("evaluation")).toEqual([
            ["resources.cpu_millis", 1000],
            ["resources.memory_mib", 1024],
            ["resources.ephemeral_storage_mib", 1024],
        ]);
        const cpu = byName(schemaFields(schemas(), "model"))[
            "resources.cpu_millis"
        ];
        expect(cpu).toMatchObject({
            label: "CPU (millicores)",
            type: "number",
            required: true,
            min: 100,
            max: 64000,
            advanced: true,
        });
    });

    it("keeps the evaluation's score and metric in the main section", () => {
        const fields = byName(schemaFields(schemas(), "evaluation"));

        expect(fields.min_score).toMatchObject({
            label: "Minimum score",
            advanced: false,
            min: 0,
            max: 1,
            value: 0.8,
        });
        expect(fields.metric).toMatchObject({
            advanced: false,
            options: ["exact", "contains"],
        });
        expect(fields.dataset_path.placeholder).toBe(
            "/datasets/test.eval.jsonl",
        );
    });

    it("leaves out what a learning draft fixes", () => {
        const names = schemaFields(schemas(), "training", {
            learningDraft: true,
        }).map((f) => f.name);

        for (const fixed of [
            "name",
            "method",
            "dataset_path",
            "dataset_sha256",
            "max_steps",
        ])
            expect(names).not.toContain(fixed);
        expect(names).toContain("image");
    });

    it("asks for a refresh while the schema has not loaded", () => {
        expect(() => schemaFields({}, "model")).toThrow(missingSchema);
        expect(() =>
            schemaFields({ ModelSpec: schemas().ModelSpec }, "model"),
        ).toThrow(missingSchema);
        expect(() => planFields(source({ schemas: {} }), "training")).toThrow(
            "Refresh the workspace to load the plan schema.",
        );
    });
});

describe("planFields", () => {
    it("starts a training form with the method note and the compute budget", () => {
        const fields = planFields(source(), "training");
        const named = byName(fields);

        expect(fields[0]).toMatchObject({
            name: "training_explanation",
            type: "note",
            live: true,
        });
        expect(named["compute_budget.max_compute_usd"]).toMatchObject({
            label: "Training compute budget ($)",
            type: "number",
            required: false,
            min: 0.01,
        });
        expect(named["compute_budget.gpu_hourly_usd"]).toMatchObject({
            label: "GPU rate per hour ($)",
            advanced: true,
        });
        expect(named["compute_budget.price_ref"]).toMatchObject({
            label: "GPU price source",
            advanced: true,
        });
    });

    it("lists prepared datasets, then workflow environments, with the chosen one filled", () => {
        const named = byName(
            planFields(source(), "training", { datasetId: "da7a5e70001" }),
        );

        expect(named.prepared_dataset).toMatchObject({
            label: "Dataset",
            value: "da7a5e70001",
            options: [
                { value: "", label: "Choose a prepared dataset" },
                {
                    value: "da7a5e70001",
                    label: "support · 12 training examples",
                },
                {
                    value: "e9v1r0n0001",
                    label: "triage-flow · 3 training examples",
                },
            ],
        });
        expect(preparedDatasets(source()).map((d) => d.environment)).toEqual([
            false,
            true,
        ]);
        expect(byName(planFields(source(), "model")).prepared_dataset).toBe(
            undefined,
        );
    });

    it("offers setups for the workspace's context and plans of the same kind to reuse", () => {
        const plans = [
            plan({ id: "a1", spec: { name: "older-tune" } }),
            plan({ id: "b2", spec: { kind: "model", name: "chat" } }),
        ];
        const profiles = [
            profile(),
            profile({ context: "other", name: "elsewhere" }, "pr0f2"),
        ];
        const named = byName(
            planFields(source({ plans, profiles }), "training"),
        );

        expect(named.compute_setup.options).toEqual([
            { value: "", label: "Configure a new setup" },
            { value: "profile:pr0f11e0001", label: "gpu-pool" },
            { value: "a1", label: "Reuse older-tune" },
        ]);
        expect(contextProfiles(source({ profiles }))).toHaveLength(1);
        expect(byName(planFields(source(), "training")).compute_setup).toBe(
            undefined,
        );
    });

    it("lets an evaluation target an existing serving plan", () => {
        const plans = [
            plan({ id: "5e7e000001cd", spec: { kind: "model", name: "chat" } }),
        ];
        const named = byName(planFields(source({ plans }), "evaluation"));

        expect(named.existing_model).toMatchObject({
            label: "Use a serving plan",
            options: [
                { value: "", label: "Enter the target manually" },
                { value: "5e7e000001cd", label: "chat · 5e7e000001" },
            ],
        });
        expect(named.training_explanation).toBe(undefined);
    });

    it("turns a learning draft into notes and a required budget", () => {
        const named = byName(
            planFields(source(), "training", { learningDraft: draft }),
        );

        expect(named.learning_draft_summary).toMatchObject({
            type: "note",
            label: "Qwen2.5-7B · support · 40 training examples",
        });
        expect(named.learning_draft_binding.label).toBe(
            "Bound training file: train.sft.jsonl. The data version and learning choices cannot change in this form. Model identity and cluster inputs still need verification.",
        );
        for (const name of [
            "compute_budget.max_compute_usd",
            "compute_budget.gpu_hourly_usd",
            "compute_budget.price_ref",
        ])
            expect(named[name].required).toBe(true);
        expect(named.prepared_dataset).toBe(undefined);
        expect(named.name).toBe(undefined);
        expect(named.method).toBe(undefined);
    });
});

describe("trainingFieldUpdate", () => {
    const fields = planFields(source(), "training");
    const environments = new Set(["e9v1r0n0001"]);

    it("shows only the selected method's fields and keeps all datasets for file methods", () => {
        const patches = trainingFieldUpdate(
            fields,
            environments,
        )({
            method: "sft",
        });

        expect(patches.reward_model_pvc).toEqual({
            hidden: true,
            required: false,
        });
        expect(patches.num_generations).toEqual({
            hidden: true,
            required: false,
        });
        expect(patches.feedback_origin).toEqual({
            hidden: true,
            required: false,
        });
        expect(patches.prepared_dataset.options).toHaveLength(3);
        expect(patches.training_explanation.label).toEqual(expect.any(String));
        // A method field the schema does not have gets no patch.
        expect(patches.kl_beta).toBe(undefined);
    });

    it("requires the reward model for GRPO", () => {
        const patches = trainingFieldUpdate(
            fields,
            environments,
        )({
            method: "grpo",
        });

        expect(patches.reward_model_pvc).toEqual({
            hidden: false,
            required: true,
        });
        expect(patches.num_generations).toEqual({
            hidden: false,
            required: true,
        });
    });

    it("offers only workflow environments to a workflow method", () => {
        const patches = trainingFieldUpdate(
            fields,
            environments,
        )({
            method: "grpo_env",
        });

        expect(patches.prepared_dataset.options).toEqual([
            { value: "", label: "Choose a workflow environment" },
            {
                value: "e9v1r0n0001",
                label: "triage-flow · 3 training examples",
            },
        ]);
        expect(patches.reward_model_pvc.hidden).toBe(true);
    });

    it("uses the fixed method when the form has no method field", () => {
        const draftFields = planFields(source(), "training", {
            method: "grpo",
            learningDraft: draft,
        });
        const patches = trainingFieldUpdate(
            draftFields,
            environments,
            "grpo",
        )({});

        expect(patches.reward_model_pvc.hidden).toBe(false);
    });
});

describe("fills", () => {
    it("a compute setup fills the kind's image and the standard volumes", () => {
        expect(profileFill("model", profile().content)).toMatchObject({
            image: `registry/serve@sha256:${"e".repeat(64)}`,
            model_pvc: "model",
            model_path: "/models/model",
            api_key_secret: "inference-key",
        });
        expect(
            profileFill(
                "evaluation",
                profile({ evaluation_image: null }).content,
            ).image,
        ).toBe("");
    });

    it("reusing a plan copies its infrastructure and resources, not its data", () => {
        const fill = planReuseFill(
            plan({
                spec: {
                    base_model_pvc: "weights",
                    dataset_path: "/datasets/x/train.sft.jsonl",
                    output_pvc: "",
                    resources: { cpu_millis: 8000, memory_mib: 65536 },
                },
            }),
        );

        expect(fill).toEqual({
            image: `registry/train@sha256:${"a".repeat(64)}`,
            base_model_pvc: "weights",
            "resources.cpu_millis": 8000,
            "resources.memory_mib": 65536,
        });
    });

    it("a serving plan fills the evaluation target", () => {
        expect(
            servingTargetFill(
                plan({
                    namespace: "faraday-synthetic-chat",
                    spec: {
                        kind: "model",
                        name: "chat",
                        served_model_name: "qwen",
                    },
                }),
            ),
        ).toEqual({
            target_namespace: "faraday-synthetic-chat",
            target_service: "chat",
            served_model_name: "qwen",
        });
    });

    it("applyFill writes only the form's own fields", () => {
        const values: Record<string, unknown> = { image: "old" };
        applyFill(
            values as never,
            { image: "new", model_pvc: "model" },
            new Set(["image"]),
        );
        expect(values).toEqual({ image: "new" });
    });

    it("names the missing dataset file and what to do for the method", () => {
        expect(datasetFile("evaluation", "sft")).toBe("test.eval.jsonl");
        expect(datasetFile("training", "sft")).toBe("train.sft.jsonl");
        expect(missingDatasetFile("train.grpo.jsonl", "grpo")).toBe(
            "train.grpo.jsonl is missing. Rebuild the dataset to export training-only prompts.",
        );
        expect(missingDatasetFile("train.dpo.jsonl", "dpo")).toBe(
            "train.dpo.jsonl is missing. Build with a rejected answer field to use preferences.",
        );
        expect(missingDatasetFile("environment.json", "grpo_env")).toMatch(
            /is missing\. Choose a workflow environment for this method\.$/,
        );
    });
});

describe("request bodies", () => {
    it("nests budget and resources and drops the helper fields", () => {
        expect(
            planBody("training", "synthetic", {
                name: "tune",
                method: "sft",
                prepared_dataset: "da7a5e70001",
                compute_setup: "profile:x",
                existing_model: "",
                "compute_budget.max_compute_usd": 25,
                "compute_budget.gpu_hourly_usd": 2.5,
                "resources.cpu_millis": 4000,
            }),
        ).toEqual({
            kind: "training",
            tenant: "synthetic",
            name: "tune",
            method: "sft",
            compute_budget: { max_compute_usd: 25, gpu_hourly_usd: 2.5 },
            resources: { cpu_millis: 4000 },
        });
        expect(planBody("model", "synthetic", { name: "chat" })).toEqual({
            kind: "model",
            tenant: "synthetic",
            name: "chat",
            resources: {},
        });
    });

    it("sends a learning draft's setup without kind or tenant, bound to its digest", () => {
        const body = planBody("training", "synthetic", { image: "x" });
        expect(learningDraftPlanRequest(draft, body)).toEqual({
            expected_digest: "b".repeat(64),
            setup: { image: "x", resources: {} },
        });
        expect(body.kind).toBe("training");
    });
});
