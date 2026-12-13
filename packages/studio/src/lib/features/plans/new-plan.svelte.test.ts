import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import type { ClusterProfile } from "#lib/features/deployment/types.ts";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openNewPlan } from "./new-plan.ts";
import type { LearningDraftForPlan } from "./plan-fields.ts";
import { plan, profile, requested, schemas, sent } from "./testing/fixtures.ts";
import type { Plan } from "./types.ts";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const sha = "5".repeat(64);
const created = plan({ id: "c4ea7ed00001", spec: { name: "new-plan" } });

interface Setup {
    plans?: Plan[];
    profiles?: ClusterProfile[];
    files?: Record<string, string>;
}

async function host({
    plans = [],
    profiles = [],
    files = { "train.sft.jsonl": sha },
}: Setup = {}) {
    const h = connectHarness(createHarness(), {
        cluster_context: "kind-faraday",
        artifacts: [
            {
                kind: "datasets",
                id: "da7a5e70001",
                name: "support",
                counts: { train: 12 },
            },
        ],
    });
    Object.assign(h.studio, {
        schemas: schemas(),
        plans,
        profiles,
        environments: {
            items: [
                {
                    id: "e9v1r0n0001",
                    name: "triage-flow",
                    counts: { train: 3 },
                },
            ],
            errors: [],
        },
    });
    h.route = async (url, options) => {
        if (url === "/v1/data/artifacts/datasets/da7a5e70001")
            return h.response(200, { files, metric: "contains" });
        if (url === "/v1/data/artifacts/environments/e9v1r0n0001")
            return h.response(200, {
                files: { "train.grpo.jsonl": "e".repeat(64) },
            });
        if (options.method === "POST") return h.response(200, created);
        if (url === "/v1/data/workspace")
            return h.response(200, { ...h.studio.workspace });
        if (url === "/v1/environments")
            return h.response(200, h.studio.environments);
        return h.normal(url);
    };
    await render(FormHost, { context: studioContext(h.studio) });
    return h;
}

const values = (h: Harness) => h.studio.form?.state?.values ?? {};

async function submit(h: Harness, name: string, label = "Create plan") {
    const form = page.getByRole("dialog", { name });
    await form.getByRole("button", { name: label }).click();
    await expect.element(form).not.toBeInTheDocument();
}

it("creates a serving plan draft, opens it and goes to its page", async () => {
    const h = await host();
    await openNewPlan(h.studio, { kind: "model" });

    const form = page.getByRole("dialog", { name: "New serving plan" });
    await expect
        .element(
            form.getByText(
                "Create a draft for tenant synthetic. This does not submit a workload.",
            ),
        )
        .toBeVisible();
    await expect
        .element(form.getByRole("combobox", { name: "Dataset" }))
        .not.toBeInTheDocument();
    await form.getByRole("textbox", { name: "Plan name" }).fill("chat");
    await form
        .getByRole("button", { name: "Compute setup & advanced settings" })
        .click();
    await form
        .getByRole("textbox", { name: "Container image" })
        .fill(`registry/serve@sha256:${"e".repeat(64)}`);
    await form
        .getByRole("textbox", { name: "Model path" })
        .fill("/models/chat");
    await submit(h, "New serving plan");

    expect(sent(h, "/v1/plans")).toMatchObject({
        kind: "model",
        tenant: "synthetic",
        name: "chat",
        image: `registry/serve@sha256:${"e".repeat(64)}`,
        model_path: "/models/chat",
        resources: {
            cpu_millis: 4000,
            memory_mib: 16384,
            ephemeral_storage_mib: 1024,
        },
    });
    expect(gotoCalls).toEqual(["/studio/models"]);
    expect(requested(h, "/v1/data/workspace")).toBe(true);
    expect(h.studio.detail).toMatchObject({
        key: "plan:c4ea7ed00001",
        view: "plan",
    });
    expect(h.studio.notice.message).toBe(
        "Draft plan created. Review it before approval.",
    );
});

it("opens nothing until Studio is connected", async () => {
    const h = createHarness();
    h.studio.schemas = schemas();

    await openNewPlan(h.studio, { kind: "model" });

    expect(h.studio.form).toBeNull();
});

it("asks for a refresh when the plan schema has not loaded", async () => {
    const h = await host();
    h.studio.schemas = {};

    await expect(openNewPlan(h.studio, { kind: "evaluation" })).rejects.toThrow(
        "Refresh the workspace to load the plan schema.",
    );
    expect(h.studio.form).toBeNull();
});

it("a chosen dataset fills its file path, hash and metric", async () => {
    const h = await host({ files: { "test.eval.jsonl": sha } });
    await openNewPlan(h.studio, {
        kind: "evaluation",
        datasetId: "da7a5e70001",
    });

    await expect
        .element(page.getByRole("dialog", { name: "New evaluation" }))
        .toBeVisible();
    await expect.poll(() => values(h).dataset_sha256).toBe(sha);
    expect(values(h)).toMatchObject({
        prepared_dataset: "da7a5e70001",
        dataset_path: "/datasets/da7a5e70001/test.eval.jsonl",
        metric: "contains",
    });
});

it("a dataset without the file the plan reads says so", async () => {
    const h = await host();
    await openNewPlan(h.studio, {
        kind: "evaluation",
        datasetId: "da7a5e70001",
    });

    await expect
        .poll(() => h.studio.notice.message)
        .toBe(
            "test.eval.jsonl is missing. Build with a rejected answer field to use preferences.",
        );
    expect(h.studio.notice.error).toBe(true);
    expect(values(h).dataset_path).toBe("");
    expect(values(h).dataset_sha256).toBe("");
});

it("training fills the method's file and clears it when the dataset lacks it", async () => {
    const h = await host();
    await openNewPlan(h.studio, { kind: "training", datasetId: "da7a5e70001" });
    const form = page.getByRole("dialog", { name: "New training plan" });

    await expect.poll(() => values(h).dataset_sha256).toBe(sha);
    expect(values(h).dataset_path).toBe(
        "/datasets/da7a5e70001/train.sft.jsonl",
    );
    await expect
        .element(
            form.getByText(
                "Start here. Teach a model using inputs and your best answers.",
            ),
        )
        .toBeVisible();

    await userEvent.selectOptions(
        form.getByRole("combobox", { name: "Training method" }),
        "dpo",
    );

    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent(
            "train.dpo.jsonl is missing. Build with a rejected answer field to use preferences.",
        );
    expect(values(h).dataset_path).toBe("");
    expect(values(h).dataset_sha256).toBe("");
    await expect
        .element(
            form.getByText(
                "Use preferred and rejected answers. No separate reward model is needed.",
            ),
        )
        .toBeVisible();
});

it("a workflow method offers only workflow environments", async () => {
    const h = await host();
    await openNewPlan(h.studio, { kind: "training", datasetId: "da7a5e70001" });
    const form = page.getByRole("dialog", { name: "New training plan" });
    await expect.poll(() => values(h).dataset_sha256).toBe(sha);

    await userEvent.selectOptions(
        form.getByRole("combobox", { name: "Training method" }),
        "grpo_env",
    );

    const dataset = form.getByRole("combobox", { name: "Dataset" });
    await expect.element(dataset).toHaveValue("");
    await expect
        .element(dataset)
        .toHaveTextContent("Choose a workflow environment");
    await expect.element(dataset).not.toHaveTextContent("support");
    expect(values(h).dataset_path).toBe("");
    await userEvent.selectOptions(dataset, "e9v1r0n0001");
    await expect
        .poll(() => values(h).dataset_path)
        .toBe("/datasets/e9v1r0n0001/train.grpo.jsonl");
    expect(requested(h, "/v1/data/artifacts/environments/e9v1r0n0001")).toBe(
        true,
    );
});

it("only GRPO shows the reward model fields", async () => {
    await host().then((h) => openNewPlan(h.studio, { kind: "training" }));
    const form = page.getByRole("dialog", { name: "New training plan" });
    await form
        .getByRole("button", { name: "Compute setup & advanced settings" })
        .click();

    await expect
        .element(form.getByRole("textbox", { name: "Reward model volume" }))
        .not.toBeInTheDocument();
    await userEvent.selectOptions(
        form.getByRole("combobox", { name: "Training method" }),
        "grpo",
    );
    await expect
        .element(form.getByRole("textbox", { name: "Reward model volume" }))
        .toBeVisible();
    await expect
        .element(form.getByRole("textbox", { name: "Reward model volume" }))
        .toBeRequired();
});

it("a saved compute setup fills the infrastructure settings", async () => {
    const h = await host({ profiles: [profile()] });
    await openNewPlan(h.studio, { kind: "training" });
    const form = page.getByRole("dialog", { name: "New training plan" });

    await userEvent.selectOptions(
        form.getByRole("combobox", { name: "Compute setup" }),
        "profile:pr0f11e0001",
    );

    await expect
        .poll(() => values(h).image)
        .toBe(`registry/train@sha256:${"b".repeat(64)}`);
    expect(values(h)).toMatchObject({
        base_model_pvc: "base-model",
        base_model_path: "/models/base",
        dataset_pvc: "dataset",
        output_pvc: "trained-model",
    });
    expect(values(h)).not.toHaveProperty("api_key_secret");
    expect(h.studio.notice.message).toBe(
        "Compute setup selected. Inputs must be staged at the configured paths before a run.",
    );
});

it("reusing a plan copies its compute settings", async () => {
    const h = await host({
        plans: [
            plan({
                id: "01d000000001",
                spec: {
                    name: "older-tune",
                    output_pvc: "weights-out",
                    resources: { cpu_millis: 9000 },
                },
            }),
        ],
    });
    await openNewPlan(h.studio, { kind: "training" });
    const form = page.getByRole("dialog", { name: "New training plan" });

    await userEvent.selectOptions(
        form.getByRole("combobox", { name: "Compute setup" }),
        "01d000000001",
    );

    await expect.poll(() => values(h).output_pvc).toBe("weights-out");
    expect(values(h)["resources.cpu_millis"]).toBe(9000);
    expect(h.studio.notice.message).toBe(
        "Compute settings copied. Check them in advanced settings before creating the plan.",
    );
});

it("an evaluation can target a serving plan", async () => {
    const h = await host({
        plans: [
            plan({
                id: "5e7e000001cd",
                namespace: "faraday-synthetic-chat",
                spec: {
                    kind: "model",
                    name: "chat",
                    served_model_name: "qwen",
                },
            }),
        ],
    });
    await openNewPlan(h.studio, { kind: "evaluation" });
    const form = page.getByRole("dialog", { name: "New evaluation" });

    await userEvent.selectOptions(
        form.getByRole("combobox", { name: "Use a serving plan" }),
        "5e7e000001cd",
    );

    await expect.poll(() => values(h).target_service).toBe("chat");
    expect(values(h)).toMatchObject({
        target_namespace: "faraday-synthetic-chat",
        served_model_name: "qwen",
    });
    await form.getByRole("textbox", { name: "Plan name" }).fill("chat-eval");
    Object.assign(values(h), {
        image: `registry/eval@sha256:${"c".repeat(64)}`,
    });
    await submit(h, "New evaluation");
    expect(sent(h, "/v1/plans")).toMatchObject({
        kind: "evaluation",
        target_service: "chat",
        metric: "exact",
        min_score: 0.8,
    });
    expect(sent(h, "/v1/plans")).not.toHaveProperty("existing_model");
    expect(gotoCalls).toEqual(["/studio/evals"]);
});

it("connecting compute to a learning draft creates a job plan from the draft", async () => {
    const h = await host();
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
    await openNewPlan(h.studio, { kind: "training", learningDraft: draft });
    const form = page.getByRole("dialog", { name: "Connect compute" });

    await expect
        .element(
            form.getByText(
                "Create an unapproved job plan for support-learning, revision 3. Verify the model, staged data and compute settings. Nothing starts here.",
            ),
        )
        .toBeVisible();
    await expect
        .element(form.getByText("Qwen2.5-7B · support · 40 training examples"))
        .toBeVisible();
    await expect
        .element(form.getByRole("textbox", { name: "Plan name" }))
        .not.toBeInTheDocument();
    await expect
        .element(form.getByRole("combobox", { name: "Dataset" }))
        .not.toBeInTheDocument();
    await expect
        .element(
            form.getByRole("spinbutton", {
                name: "Training compute budget ($)",
            }),
        )
        .toBeRequired();
    Object.assign(values(h), {
        image: `registry/train@sha256:${"a".repeat(64)}`,
        "compute_budget.max_compute_usd": 20,
        "compute_budget.gpu_hourly_usd": 2,
        "compute_budget.price_ref": "quote-7",
    });
    await submit(h, "Connect compute", "Create job plan");

    expect(sent(h, "/v1/training-drafts/1ea4d4af7001/plan")).toMatchObject({
        expected_digest: "b".repeat(64),
        setup: {
            image: `registry/train@sha256:${"a".repeat(64)}`,
            compute_budget: {
                max_compute_usd: 20,
                gpu_hourly_usd: 2,
                price_ref: "quote-7",
            },
        },
    });
    const setup = (
        sent(h, "/v1/training-drafts/1ea4d4af7001/plan") as { setup: object }
    ).setup;
    expect(setup).not.toHaveProperty("kind");
    expect(setup).not.toHaveProperty("tenant");
    expect(requested(h, "/v1/plans")).toBe(true);
    expect(gotoCalls).toEqual(["/studio/training"]);
});
