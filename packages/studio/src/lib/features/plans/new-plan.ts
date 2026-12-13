import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import { isWorkflowMethod } from "#lib/features/training/methods.ts";
import { FormState, type FormValues } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import { openPlan } from "./open.ts";
import {
    applyFill,
    datasetFile,
    learningDraftPlanRequest,
    missingDatasetFile,
    planBody,
    planFields,
    planReuseFill,
    preparedDatasets,
    profileFill,
    selectedMethod,
    servingTargetFill,
    trainingFieldUpdate,
    type LearningDraftForPlan,
} from "./plan-fields.ts";
import type { Plan, PlanKind } from "./types.ts";

export type { LearningDraftForPlan };

export interface NewPlanOptions {
    kind: PlanKind;
    /** The training method, such as "sft", for training plans. */
    method?: string;
    /** A dataset to fill in, as "Evaluate this dataset" and "Train with these examples" do. */
    datasetId?: string;
    /** Turns the form into "Connect compute", which makes a job plan from this draft. */
    learningDraft?: LearningDraftForPlan | null;
}

interface ArtifactManifest {
    files?: Record<string, string>;
    metric?: string;
    spec?: { metric?: string };
}

const pagePaths = {
    model: "/(app)/models",
    evaluation: "/(app)/evals",
    training: "/(app)/training",
} as const;

const titles: Record<PlanKind, string> = {
    model: "New serving plan",
    evaluation: "New evaluation",
    training: "New training plan",
};

const message = (error: unknown) =>
    error instanceof Error ? error.message : String(error);

/**
 * Opens the form that creates a plan of `options.kind` from the API schema. Creating a plan
 * never starts a workload. Opens nothing while Studio is not connected, and rejects when
 * the plan schema has not loaded.
 */
export async function openNewPlan(
    studio: Studio,
    options: NewPlanOptions,
): Promise<void> {
    if (!studio.requireConnection()) return;
    const {
        kind,
        method = "sft",
        datasetId = "",
        learningDraft = null,
    } = options;
    const epoch = studio.epoch;
    const tenant = studio.workspace?.tenant ?? "";
    const fields = planFields(studio, kind, {
        method,
        datasetId,
        learningDraft,
    });
    const names = new Set(fields.map((f) => f.name));
    const preparedIds = new Set(
        names.has("prepared_dataset")
            ? preparedDatasets(studio).map((a) => a.id)
            : [],
    );
    const environmentIds = new Set(
        studio.environments.items.map((e) => String(e.id)),
    );
    const state = new FormState();

    async function usePreparedDataset(values: FormValues): Promise<void> {
        const id = String(values.prepared_dataset ?? "");
        if (!id || !preparedIds.has(id)) return;
        const chosen = selectedMethod(values);
        const file = datasetFile(kind, chosen);
        const artifactKind = environmentIds.has(id)
            ? "environments"
            : "datasets";
        const manifest = await studio.api<ArtifactManifest>(
            `/v1/data/artifacts/${artifactKind}/${encodeURIComponent(id)}`,
        );
        // A response for an earlier choice must not overwrite a newer one.
        if (
            studio.form !== request ||
            values.prepared_dataset !== id ||
            selectedMethod(values) !== chosen
        )
            return;
        const sha256 = manifest.files?.[file];
        if (!sha256) {
            values.dataset_path = "";
            values.dataset_sha256 = "";
            throw new Error(missingDatasetFile(file, chosen));
        }
        values.dataset_path = `/datasets/${id}/${file}`;
        values.dataset_sha256 = sha256;
        const metric = manifest.metric || manifest.spec?.metric;
        if (names.has("metric") && metric) values.metric = metric;
    }

    function chooseComputeSetup(values: FormValues): void {
        const value = String(values.compute_setup ?? "");
        if (value.startsWith("profile:")) {
            const profile = studio.profiles.find(
                (p) => `profile:${p.id}` === value,
            )?.content;
            if (!profile) return;
            applyFill(values, profileFill(kind, profile), names);
            studio.notify(
                "Compute setup selected. Inputs must be staged at the configured paths before a run.",
            );
            return;
        }
        const plan = studio.plans.find((p) => p.id === value);
        if (!plan) return;
        applyFill(values, planReuseFill(plan), names);
        studio.notify(
            "Compute settings copied. Check them in advanced settings before creating the plan.",
        );
    }

    async function create(values: Record<string, unknown>): Promise<void> {
        if (epoch !== studio.epoch)
            throw new Error("Reconnect before creating this plan.");
        const body = planBody(kind, tenant, values);
        const plan = learningDraft
            ? await studio.post<Plan>(
                  `/v1/training-drafts/${encodeURIComponent(learningDraft.id)}/plan`,
                  learningDraftPlanRequest(learningDraft, body),
              )
            : await studio.post<Plan>("/v1/plans", body);
        if (epoch !== studio.epoch) return;
        await studio.refresh();
        if (epoch !== studio.epoch) return;
        await goto(resolve(pagePaths[kind]));
        if (epoch !== studio.epoch) return;
        openPlan(studio, plan);
        studio.notify("Draft plan created. Review it before approval.");
    }

    const request: FormRequest = {
        title: learningDraft ? "Connect compute" : titles[kind],
        description: learningDraft
            ? `Create an unapproved job plan for ${learningDraft.spec.name}, revision ${learningDraft.revision}. Verify the model, staged data and compute settings. Nothing starts here.`
            : `Create a draft for tenant ${tenant}. This does not submit a workload.`,
        fields,
        state,
        update:
            kind === "training"
                ? trainingFieldUpdate(fields, environmentIds, method)
                : undefined,
        onChange(name, values) {
            if (
                name === "method" &&
                isWorkflowMethod(values.method) &&
                values.prepared_dataset &&
                !environmentIds.has(String(values.prepared_dataset))
            ) {
                values.prepared_dataset = "";
                values.dataset_path = "";
                values.dataset_sha256 = "";
            }
            if (name === "method" || name === "prepared_dataset")
                return usePreparedDataset(values);
            if (name === "compute_setup") chooseComputeSetup(values);
            if (name === "existing_model") {
                const plan = studio.plans.find(
                    (p) => p.id === values.existing_model,
                );
                if (plan) applyFill(values, servingTargetFill(plan), names);
            }
        },
        submitLabel: learningDraft ? "Create job plan" : "Create plan",
        advancedLabel: "Compute setup & advanced settings",
        onSubmit: (values) => create(values),
    };
    if (!studio.openForm(request)) return;
    if (datasetId && !learningDraft) {
        state.seed(fields);
        usePreparedDataset(state.values).catch((error) =>
            studio.notify(message(error), true),
        );
    }
}
