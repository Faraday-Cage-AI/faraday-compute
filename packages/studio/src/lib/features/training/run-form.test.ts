import { afterEach, expect, it, vi } from "vitest";
import { resolveFields } from "#lib/forms/index.ts";
import {
    connectHarness,
    createHarness,
    until,
} from "#lib/test/studio-harness.ts";
import {
    draftReadyKey,
    openManagedRunForm,
    runFormContext,
    runFormBudget,
    runFormCost,
    runFormFields,
    runFormRateLabel,
} from "./run-form.ts";
import { compatibleModels, managedObjectives } from "./run-request.ts";
import { savedDraft } from "./testing/draft-fixtures.ts";
import { sagemakerCatalog, writesOf } from "./testing/fixtures.ts";
import type { LearningDraft, ManagedCatalog } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const dataset = {
    kind: "datasets",
    id: "da7a5e70001",
    name: "support",
    metric: "json_match",
};

it("applies the workspace LoRA defaults without selecting an incompatible model", () => {
    const catalog = sagemakerCatalog({
        models: [
            { name: "small", kind: "causal-lm", methods: ["sft", "dpo"] },
            { name: "large", kind: "causal-lm", methods: ["sft"] },
        ],
        session_defaults: {
            sft_model: "large",
            sft_steps: 210,
            metric: "json_match",
            serving_requests: 32,
            idle_seconds: 300,
        },
        inference_allowance: { remaining_requests: 23 },
    });
    const values = (method: string) =>
        Object.fromEntries(
            runFormFields(catalog, [], method).map((f) => [f.name, f.value]),
        );
    expect(values("sft")).toMatchObject({
        model: "large",
        "recipe.max_steps": 210,
        "recipe.lora_rank": 16,
        "evaluation.metric": "json_match",
        serving_requests: 23,
    });
    expect(values("dpo")).toMatchObject({
        model: "small",
        "recipe.max_steps": 64,
    });
});

function host(catalog: ManagedCatalog) {
    const h = connectHarness(createHarness(), {
        artifacts: [dataset] as never,
    });
    h.studio.managed.catalog = catalog;
    return h;
}

function opened(h: ReturnType<typeof host>) {
    const request = h.studio.form;
    if (!request?.state) throw new Error("No run form is open");
    const context = runFormContext(request);
    if (!context) throw new Error("The open form is not a run form");
    const values = request.state.values;
    const field = (name: string) =>
        resolveFields(context.fields, values, context.update).find(
            (f) => f.name === name,
        );
    const change = (name: string, value: string | number) => {
        values[name] = value;
        request.onChange?.(name, values);
    };
    return { request, context, values, field, change };
}

it("test_training_objective_selects_compatible_models_and_keeps_custom_rate", () => {
    const catalog = sagemakerCatalog({
        models: [
            { name: "first", kind: "causal-lm", methods: ["sft"] },
            { name: "pair", kind: "causal-lm", methods: ["dpo"] },
            { name: "score", kind: "reward-model", methods: ["reward"] },
        ],
        compute_rate: {
            hourly_usd: "1.515",
            run_overhead_usd: "0.1",
            cleanup_seconds: 1800,
        },
    });
    expect(managedObjectives(catalog)).toEqual(["sft", "dpo"]);
    expect(compatibleModels(catalog, "dpo")).toEqual(["pair"]);
    const h = host(catalog);
    expect(openManagedRunForm(h.studio)).toBe(true);
    const { request, values, field, change } = opened(h);
    expect(request.title).toBe("New training run");
    expect(values.model).toBe("first");
    expect(values["recipe.learning_rate"]).toBe(0.0002);

    change("recipe.method", "dpo");
    expect(values.model).toBe("pair");
    expect(field("model")?.options).toEqual([{ value: "pair", label: "pair" }]);
    expect(values["recipe.learning_rate"]).toBe(0.00005);

    // A rate the person typed is kept when the method changes.
    change("recipe.learning_rate", 0.0001);
    change("recipe.method", "sft");
    expect(values.model).toBe("first");
    expect(values["recipe.learning_rate"]).toBe(0.0001);
    expect(field("feedback_origin")).toMatchObject({
        hidden: true,
        disabled: true,
    });
    expect(field("reward_model")).toMatchObject({ disabled: true });
    expect(field("serving_seconds")).toMatchObject({ disabled: false });

    // The dataset's own metric becomes the evaluation metric.
    change("source", dataset.id);
    expect(values["evaluation.metric"]).toBe("json_match");
    expect(runFormCost(catalog, values, "sft")).toBe(
        "Required allowance: $1.23625 training + $1.13625 evaluation and serving. Includes a cleanup reserve.",
    );
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("test_bound_form_shows_reviewed_choices_and_no_infrastructure_or_retyping_fields", async () => {
    const catalog = sagemakerCatalog({
        execution: "local-qualification",
        project: "inventory",
        compute_rate: { hourly_usd: "0", run_overhead_usd: "0" },
        models: [{ name: "tiny", kind: "causal-lm", methods: ["sft"] }],
    });
    const draft = savedDraft({ revision: 3 }) as unknown as LearningDraft;
    const h = host(catalog);
    let readiness: unknown = {
        digest: draft.digest,
        ready: true,
        blockers: [],
    };
    h.route = async (path) =>
        path === `/v1/managed-runs/drafts/${draft.id}`
            ? h.response(200, readiness)
            : h.normal(path);

    expect(openManagedRunForm(h.studio, { draft })).toBe(true);
    const { request, context, values, field } = opened(h);
    expect(request.title).toBe("Review training run");
    expect(context.draft).toBe(draft);
    for (const name of [
        "name",
        "source",
        "model",
        "recipe.method",
        "recipe.max_steps",
        "context",
        "namespace",
    ])
        expect(request.fields.some((f) => f.name === name)).toBe(false);
    expect(values[draftReadyKey]).toBe("Checking this draft…");
    expect(request.canSubmit?.(values)).toBe(false);
    await until(() => values[draftReadyKey] === "ready");
    expect(request.canSubmit?.(values)).toBe(true);
    expect(field("draft_status")).toMatchObject({ hidden: true });
    expect(runFormRateLabel(catalog)).toBe("Local CPU · Synthetic data only");

    // A draft edited since it was opened, or one with blockers, cannot start a run.
    readiness = { digest: "newer", ready: true };
    openManagedRunForm(h.studio, { draft });
    const changed = opened(h);
    await until(() => changed.values[draftReadyKey] !== "Checking this draft…");
    expect(changed.values[draftReadyKey]).toMatch(/draft changed/);
    expect(changed.request.canSubmit?.(changed.values)).toBe(false);
    expect(changed.field("draft_status")).toMatchObject({
        hidden: false,
        label: "This draft changed. Reopen it before starting a run.",
    });

    readiness = {
        digest: draft.digest,
        ready: false,
        blockers: ["Review the data"],
    };
    openManagedRunForm(h.studio, { draft });
    const blocked = opened(h);
    await until(() => blocked.values[draftReadyKey] === "Review the data");
    expect(blocked.request.canSubmit?.(blocked.values)).toBe(false);

    // A readiness reply for a closed form changes nothing.
    openManagedRunForm(h.studio, { draft });
    const closed = opened(h);
    h.studio.closeForm();
    await new Promise((r) => setTimeout(r, 0));
    expect(closed.values[draftReadyKey]).toBe("Checking this draft…");
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("test_policy_picker_filters_dataset_and_model_and_reward_skips_serving", () => {
    const catalog = sagemakerCatalog({
        models: [
            { name: "small", kind: "causal-lm", methods: ["grpo", "reward"] },
        ],
        compute_rate: { hourly_usd: "1.2", run_overhead_usd: "0" },
        reward_models: [
            {
                name: "reward-123",
                run_id: "123",
                label: "score",
                feedback_origin: "synthetic",
                dataset: dataset.id,
                models: ["small"],
            },
        ],
    });
    const h = host(catalog);
    openManagedRunForm(h.studio);
    const { values, field, change } = opened(h);
    expect(values["recipe.method"]).toBe("reward");
    change("recipe.method", "grpo");
    expect(field("reward_model")?.options).toEqual([
        { value: "", label: "Train a reward model on this dataset first" },
    ]);
    change("source", dataset.id);
    expect(values.reward_model).toBe("reward-123");
    expect(field("reward_model")?.options).toEqual([
        { value: "", label: "Choose a reward model" },
        { value: "reward-123", label: "score · synthetic · 123" },
    ]);
    expect(field("recipe.num_generations")).toMatchObject({ hidden: false });
    expect(values["recipe.learning_rate"]).toBe(0.000005);

    change("recipe.method", "reward");
    for (const name of [
        "max_serving_usd",
        "serving_seconds",
        "evaluation.metric",
    ])
        expect(field(name)).toMatchObject({ hidden: true, disabled: true });
    expect(field("feedback_origin")).toMatchObject({ hidden: false });
    expect(field("reward_model")).toMatchObject({ hidden: true });
    expect(runFormCost(catalog, values, "reward")).toBe(
        "$0.3 training. Saves a scorer for GRPO. No inference endpoint.",
    );
    h.studio.closeForm();
    openManagedRunForm(h.studio, { rewardRunId: "123" });
    expect(opened(h).values).toMatchObject({
        "recipe.method": "grpo",
        model: "small",
        source: dataset.id,
        reward_model: "reward-123",
    });
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("test_synthetic_only_compute_offers_only_synthetic_preferences", () => {
    const h = host(
        sagemakerCatalog({
            synthetic_only: true,
            models: [{ name: "small", kind: "causal-lm", methods: ["reward"] }],
        }),
    );
    openManagedRunForm(h.studio);
    const { values, field } = opened(h);
    expect(values.feedback_origin).toBe("synthetic");
    expect(field("feedback_origin")?.options).toEqual([
        { value: "synthetic", label: "Synthetic preferences" },
    ]);
});

it("refuses to open without compute or a base model and while a submission is pending", () => {
    const h = host(sagemakerCatalog({ available: false, reason: "Offline." }));
    expect(() => openManagedRunForm(h.studio)).toThrow("Offline.");
    h.studio.managed.catalog = sagemakerCatalog({ models: [] });
    expect(() => openManagedRunForm(h.studio)).toThrow(/No base models/);
    h.studio.managed.catalog = sagemakerCatalog({
        models: [{ name: "tiny", kind: "causal-lm", methods: ["sft"] }],
    });
    h.studio.page = "training";
    h.studio.managed.tab = "drafts";
    h.studio.managed.pending = {
        id: "x",
        body: "{}",
        path: "/v1/managed-runs",
        epoch: h.studio.epoch,
    };
    expect(openManagedRunForm(h.studio)).toBe(false);
    expect(h.studio.form).toBe(null);
    expect(h.studio.managed.tab).toBe("runs");
    expect(h.studio.notice.message).toBe(
        "Check your last submission before starting another run.",
    );
    expect(h.calls).toHaveLength(0);
});

it("only pins an approved GPU on explicit selection and keeps the compute ceiling", async () => {
    const { managedRunRequest } = await import("./run-request.ts");
    const catalog = sagemakerCatalog({
        models: [{ name: "tiny", kind: "causal-lm", methods: ["sft"] }],
        compute_rate: {
            hourly_usd: "1.7",
            instance_types: ["ml.g6.xlarge", "ml.g5.xlarge"],
            gpu_rates: {
                training: { "ml.g6.xlarge": "1.2", "ml.g5.xlarge": "1.5" },
                serving: { "ml.g6.xlarge": "1.3", "ml.g5.xlarge": "1.6" },
            },
        },
    });
    const fields = runFormFields(catalog, [dataset], "sft");
    const gpu = fields.find((f) => f.name === "instance_type");
    expect(gpu?.value).toBe("");
    expect(
        gpu?.options?.map((o) => (typeof o === "string" ? o : o.value)),
    ).toEqual(["", "ml.g6.xlarge", "ml.g5.xlarge"]);
    const values = Object.fromEntries(fields.map((f) => [f.name, f.value]));
    expect(managedRunRequest(values, "id")).not.toHaveProperty("instance_type");
    values.instance_type = "ml.g5.xlarge";
    expect(managedRunRequest(values, "id").instance_type).toBe("ml.g5.xlarge");
    const label = runFormRateLabel(catalog, values.instance_type);
    expect(label).toMatch(/1\.50*\/h.*1\.60*\/h.*1\.70*\/h max/);
    delete catalog.compute_rate?.instance_types;
    expect(
        runFormFields(catalog, [dataset], "sft").some(
            (f) => f.name === "instance_type",
        ),
    ).toBe(false);
});

it("checks both caps for SFT and only the training cap for a reward model", () => {
    const catalog = sagemakerCatalog({
        compute_rate: {
            hourly_usd: "1.515",
            cleanup_seconds: 1800,
            run_overhead_usd: "0.1",
        },
        compute_allowance: {
            available_usd: "2",
            active_runs: 0,
            max_active_runs: 2,
        },
    });
    const values = {
        max_training_usd: "1.23625",
        max_serving_usd: "1.13625",
        training_timeout_seconds: 900,
        serving_seconds: 900,
    };
    expect(runFormBudget(catalog, values, "sft")?.problem).toContain(
        "Shorten the time limits",
    );
    expect(runFormBudget(catalog, values, "reward")).toMatchObject({
        hold: "$1.23625",
        problem: "",
        reduce: null,
    });
    expect(
        runFormBudget(catalog, { ...values, max_training_usd: "1.5" }, "reward")
            ?.reduce,
    ).toEqual({ total: "$1.23625", training: "1.236250", serving: undefined });
    expect(
        runFormBudget(catalog, { ...values, max_training_usd: "" }, "sft"),
    ).toBeNull();
});
