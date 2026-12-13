import { openEnvironment } from "#lib/features/environments/open.ts";
import { json, short, timestamp } from "#lib/format/index.ts";
import {
    FormState,
    slugField,
    type FieldSpec,
    type FormValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { TraceEnvironmentPreview } from "../types.ts";
import { showPage } from "./trace.ts";
import type { TraceDetail, TraceEnvironmentPlan } from "./types.ts";

/** The detail view of a previewed environment. It takes no params; its key is its name. */
export const environmentPreviewView = "trace-environment-preview";

/** At most this many reviewed examples go into one environment. */
export const environmentExampleLimit = 100;

/** Approved, non-comparison traces whose permission covers training and evaluation. */
export function approvedTraceExamples(
    items: readonly unknown[],
): TraceDetail[] {
    return (items as TraceDetail[]).filter(
        (record) =>
            record.status === "approved" &&
            !record.comparison &&
            ["training", "evaluation"].every((use) =>
                record.body.consent?.policy?.allowed_uses?.includes(use),
            ),
    );
}

/** Examples grouped by workflow, data origin and permission, which never mix. */
export function traceExampleGroups(
    approved: readonly TraceDetail[],
): TraceDetail[][] {
    const grouped = new Map<string, TraceDetail[]>();
    for (const record of approved) {
        const key = json([
            record.body.workflow,
            record.body.evidence_kind,
            record.body.consent?.policy,
        ]);
        const group = grouped.get(key);
        if (group) group.push(record);
        else grouped.set(key, [record]);
    }
    return [...grouped.values()];
}

const groupLabel = (records: readonly TraceDetail[]) => {
    const first = records[0];
    const rights = first.body.consent?.policy?.rights_ref ?? "";
    return `${first.body.workflow} · ${first.project} · ${records.length} reviewed · ${rights.slice(0, 80)}`;
};

const exampleOptions = (records: readonly TraceDetail[]) =>
    records.map((record) => ({
        value: record.id,
        label: `${short(record.trace_id)} · ${record.body.source_kind} · ${timestamp(record.created_at)}`,
    }));

const firstExamples = (records: readonly TraceDetail[]) =>
    records.slice(0, environmentExampleLimit).map((record) => record.id);

/** The preview that may still be built: from this connection and not started yet. */
export function currentTracePreview(
    studio: Studio,
): TraceEnvironmentPreview | null {
    const preview = studio.traceEnvironmentPreview;
    return preview && preview.epoch === studio.epoch ? preview : null;
}

export function showTraceEnvironmentPlan(
    studio: Studio,
    plan: TraceEnvironmentPlan,
): void {
    studio.openDetail({
        key: environmentPreviewView,
        title: plan.selection.name,
        label: "Environment preview",
        view: environmentPreviewView,
    });
}

/**
 * Opens "Build a workflow environment" from reviewed traces. `previous` restores the
 * name and trace selection. Returns false when the form did not open.
 */
export function planTraceEnvironment(
    studio: Studio,
    previous: { name?: string; trace_ids?: string[] } = {},
): boolean {
    if (!studio.requireConnection()) return false;
    const groups = traceExampleGroups(
        approvedTraceExamples(studio.traces.items),
    );
    if (!groups.length) {
        studio.notify(
            "Approve an example with training and evaluation permission first.",
        );
        studio.closeDetail();
        void showPage(studio, "traces");
        return false;
    }
    const initial = Math.max(
        0,
        groups.findIndex((group) =>
            group.some((record) => previous.trace_ids?.includes(record.id)),
        ),
    );
    const suggested = (index: number) =>
        `${groups[index][0].body.workflow.slice(0, 51)}-environment`;
    let suggestedName = suggested(initial);
    const group = (values: FormValues) =>
        groups[Number(values.workflow)] ?? groups[0];
    const epoch = studio.epoch;
    const fields: FieldSpec[] = [
        {
            name: "workflow",
            label: "Reviewed workflow",
            value: String(initial),
            options: groups.map((records, index) => ({
                value: String(index),
                label: groupLabel(records),
            })),
            hint: "Workflows with different permissions stay separate. Up to 100 loaded examples from this workflow are selected. Adjust them below. More examples can be loaded from the Trace inbox.",
        },
        slugField("name", "Environment name", previous.name || suggestedName),
        {
            name: "trace_ids",
            label: "Reviewed examples · up to 100",
            type: "choices",
            value: previous.trace_ids || firstExamples(groups[initial]),
            options: exampleOptions(groups[initial]),
        },
    ];
    return studio.openForm({
        title: "Build a workflow environment",
        description:
            "Start with reviewed examples already in this workspace. Preview the split before creating a separate training and evaluation package.",
        fields,
        state: new FormState(),
        update: (values) => ({
            trace_ids: { options: exampleOptions(group(values)) },
        }),
        onChange: (name, values) => {
            if (name !== "workflow") return;
            const chosen = Number(values.workflow);
            const index = groups[chosen] ? chosen : 0;
            if (values.name === suggestedName) values.name = suggested(index);
            suggestedName = suggested(index);
            values.trace_ids = firstExamples(groups[index]);
        },
        submitLabel: "Preview environment",
        onSubmit: async (values) => {
            const ids = Array.isArray(values.trace_ids) ? values.trace_ids : [];
            if (!ids.length || ids.length > environmentExampleLimit)
                throw new Error("Select between 1 and 100 reviewed examples.");
            const plan = await studio.post<TraceEnvironmentPlan>(
                "/v1/traces/environment-plan",
                { name: values.name, trace_ids: ids },
            );
            if (epoch !== studio.epoch) return;
            studio.traceEnvironmentPreview = { plan, epoch, started: false };
            showTraceEnvironmentPlan(studio, plan);
        },
    });
}

/**
 * Builds the previewed environment once, then opens it on the Environments page. Throws
 * when there is no current preview, the separate copy is not acknowledged, or the build
 * fails. A failed build keeps the preview started: previewing again makes a new one.
 */
export async function buildTraceEnvironment(
    studio: Studio,
    acknowledged: boolean,
): Promise<void> {
    const preview = currentTracePreview(studio);
    if (!preview || preview.started)
        throw new Error("Preview the current examples before building.");
    if (!acknowledged)
        throw new Error(
            "Acknowledge the environment's separate retention first.",
        );
    preview.started = true;
    const plan = preview.plan as unknown as TraceEnvironmentPlan;
    const environment = await studio.post<{ id: string; name?: string }>(
        "/v1/traces/environments",
        {
            ...plan.selection,
            approved_plan: plan.digest,
            acknowledge_copy: true,
        },
    );
    if (preview.epoch !== studio.epoch) return;
    await studio.refresh();
    if (preview.epoch !== studio.epoch) return;
    studio.traceEnvironmentPreview = null;
    await showPage(studio, "environments");
    if (preview.epoch !== studio.epoch) return;
    openEnvironment(studio, { id: environment.id, name: environment.name });
    studio.notify(
        "Environment ready. Compare models or draft workflow training next.",
    );
}
