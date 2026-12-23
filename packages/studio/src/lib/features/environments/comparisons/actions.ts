import type { FormValues } from "#lib/forms/index.ts";
import { componentSection } from "#lib/forms/component-section.ts";
import { studioContext } from "#lib/state/context.ts";
import { modelChoices } from "#lib/features/inference/model-labels.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { BenchmarkPlan, BenchmarkSpec } from "../types.ts";
import {
    benchmarkRequest,
    comparisonFields,
    coverageControls,
    needsJsonActions,
} from "./benchmark-form.ts";
import { reviewChoices, verifyReviewPlan } from "./reply-review.ts";
import { environmentLoadTest } from "./messages.ts";
import {
    endpointConfig,
    type ComparisonEnvironment,
    type ComparisonPlan,
    type ComparisonSpec,
} from "./types.ts";

/** What the "comparison-choice" view shows. */
export type ComparisonChoice = "endpoints" | "tasks" | "choose";

/** Environments whose sources still permit new comparisons. */
export function eligibleEnvironments(studio: Studio): ComparisonEnvironment[] {
    return (
        studio.environments.items as unknown as ComparisonEnvironment[]
    ).filter((e) => e.source_eligibility?.usable !== false);
}

function openChoice(studio: Studio, kind: ComparisonChoice, model = ""): void {
    const endpoints = kind === "endpoints";
    studio.openDetail({
        key: "comparison-choice",
        title: endpoints
            ? "Compare with frontier models"
            : "Choose evaluation tasks",
        label: endpoints ? "Evaluations" : "New comparison",
        view: "comparison-choice",
        params: model ? { kind, model } : { kind },
    });
}

/**
 * Starts a model comparison: the environment chooser when several environments are
 * eligible, the comparison form when one is, or the "Compare with frontier models" view
 * when no model endpoint exists. `model` preselects an endpoint by name.
 */
export function startModelComparison(studio: Studio, model?: string): void {
    if (
        model &&
        !studio.endpoints.some((e) => endpointConfig(e).name === model)
    )
        throw new Error(
            "This model is no longer registered. Refresh Models and try again.",
        );
    if (!studio.endpoints.length) {
        openChoice(studio, "endpoints");
        return;
    }
    const items = eligibleEnvironments(studio);
    if (!items.length) {
        openChoice(studio, "tasks");
        return;
    }
    if (items.length === 1) {
        compareEnvironment(
            studio,
            items[0].id,
            model ? { models: [model] } : {},
        );
        return;
    }
    openChoice(studio, "choose", model);
}

/**
 * Opens the comparison form for an environment. `previous` restores earlier choices (a
 * new review never reuses an approval). Returns false when the form did not open.
 */
export function compareEnvironment(
    studio: Studio,
    environmentId: string,
    previous: Partial<BenchmarkSpec> = {},
): boolean {
    const blind = previous.blind_review === true;
    if (!studio.endpoints.length && !blind) {
        startModelComparison(studio);
        return false;
    }
    const environment = studio.environments.items.find(
        (e) => e.id === environmentId,
    ) as ComparisonEnvironment | undefined;
    const fromDataset = environment?.dataset_id;
    const spec = {
        ...(fromDataset ? { protocol: "direct_answer" } : {}),
        ...previous,
        ...(blind ? { protocol: "direct_answer", split: "dev" } : {}),
    } as ComparisonSpec;
    const coverage = coverageControls(environment?.counts, spec);
    const epoch = studio.epoch;
    const prior = studio.detail;
    const page = studio.page;
    const onChange = (name: string, values: FormValues) => {
        if (blind) return;
        coverage.change(name, values);
        if (name !== "models") return;
        const names = (values.models as readonly string[] | null) ?? [];
        if (
            values.protocol !== "direct_answer" &&
            needsJsonActions(studio.endpoints, names)
        )
            values.protocol = "json_actions";
    };
    const opened = studio.openForm({
        title: blind ? "Compare replies blind" : "Benchmark models",
        description: blind
            ? "Choose two models. Rate their replies to the same development questions before seeing the scores."
            : "Compare accuracy, latency and cost per successful task.",
        fields: comparisonFields(
            studio.endpoints,
            spec,
            environment?.counts?.dev,
        ),
        update: blind ? undefined : coverage.update,
        picker: {
            heading: String(environment?.name || "Evaluation settings"),
            note: "Nothing runs until you approve the budget.",
            content: componentSection(() => import("./model-picker.svelte"), {
                context: studioContext(studio),
                props: (values) => ({
                    blind,
                    environment,
                    get values() {
                        return values();
                    },
                    select: (models: string[]) => {
                        values().models = models;
                        onChange("models", values());
                    },
                }),
            }),
        },
        submitLabel: "Review budget",
        advancedLabel: "Advanced settings",
        advancedOpen: environmentLoadTest(spec) || !!spec.prompt_search,
        onChange,
        canSubmit: (values) => {
            const selected = values.models as string[];
            if (!selected?.length || selected.length > 4) return false;
            if (blind && (selected.length !== 2 || selected[0] === selected[1]))
                return false;
            const choices = blind
                ? reviewChoices(studio, environment)
                : modelChoices(studio);
            return selected.every((n) =>
                choices.some((c) => c.name === n && !c.reason),
            );
        },
        onClose: () => {
            if (
                prior &&
                !studio.detail &&
                !studio.form &&
                page === studio.page &&
                epoch === studio.epoch &&
                studio.connected
            )
                studio.openDetail(prior);
        },
        onSubmit: async (values) => {
            const request = benchmarkRequest(values, studio.endpoints, blind);
            const plan = await studio.post<ComparisonPlan>(
                `/v1/environments/${encodeURIComponent(environmentId)}/benchmark-plan`,
                request,
            );
            if (epoch !== studio.epoch || !studio.connected) return;
            if (blind)
                verifyReviewPlan(
                    plan,
                    environmentId,
                    request,
                    environment?.dataset_id,
                );
            showEnvironmentPreview(studio, environmentId, plan);
        },
    });
    if (opened && prior) studio.closeDetail();
    return opened;
}

/**
 * Keeps `plan` as `studio.environmentPreview` and opens its review ("Review comparison",
 * view `environment-preview`). Nothing runs or is charged until the person approves.
 */
export function showEnvironmentPreview(
    studio: Studio,
    environmentId: string,
    plan: BenchmarkPlan,
): void {
    const continuation = (plan as ComparisonPlan).resume;
    if (continuation && continuation.run_id !== plan.spec?.resume_run_id)
        throw new Error("Check the original report before resuming.");
    const runId = continuation?.run_id ?? crypto.randomUUID();
    studio.environmentPreview = {
        id: environmentId,
        plan,
        runId,
        started: false,
        needsReview: false,
    };
    studio.environmentWorker =
        ((plan as ComparisonPlan).worker as typeof studio.environmentWorker) ??
        null;
    studio.openDetail({
        key: `environment-preview:${runId}`,
        title: "Review comparison",
        label: "No model calls made",
        view: "environment-preview",
        params: { id: environmentId, run: runId },
    });
}
