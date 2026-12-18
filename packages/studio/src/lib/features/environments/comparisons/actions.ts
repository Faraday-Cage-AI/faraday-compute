import type { Studio } from "#lib/state/studio.svelte.ts";
import type { BenchmarkPlan, BenchmarkSpec } from "../types.ts";
import {
    benchmarkRequest,
    comparisonFields,
    coverageControls,
    needsJsonActions,
} from "./benchmark-form.ts";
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
    if (!studio.endpoints.length) {
        startModelComparison(studio);
        return false;
    }
    const fromDataset = studio.environments.items.some(
        (e) => e.id === environmentId && e.dataset_id,
    );
    const spec = {
        ...(fromDataset ? { protocol: "direct_answer" } : {}),
        ...previous,
    } as ComparisonSpec;
    const coverage = coverageControls(
        eligibleEnvironments(studio).find((e) => e.id === environmentId)
            ?.counts,
        spec,
    );
    const epoch = studio.epoch;
    return studio.openForm({
        title: "Benchmark models",
        description:
            "Same tasks. Pass rate, latency and cost per successful task. No requests until you review the budget.",
        fields: comparisonFields(studio.endpoints, spec),
        update: coverage.update,
        submitLabel: "Preview comparison",
        advancedLabel: "Tools, repeats and load test",
        advancedOpen: environmentLoadTest(spec),
        onChange: (name, values) => {
            coverage.change(name, values);
            if (name !== "models") return;
            const names = (values.models as readonly string[] | null) ?? [];
            if (
                values.protocol !== "direct_answer" &&
                needsJsonActions(studio.endpoints, names)
            )
                values.protocol = "json_actions";
        },
        onSubmit: async (values) => {
            const request = benchmarkRequest(values, studio.endpoints);
            const plan = await studio.post<ComparisonPlan>(
                `/v1/environments/${encodeURIComponent(environmentId)}/benchmark-plan`,
                request,
            );
            if (epoch !== studio.epoch || !studio.connected) return;
            showEnvironmentPreview(studio, environmentId, plan);
        },
    });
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
    const runId = crypto.randomUUID();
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
