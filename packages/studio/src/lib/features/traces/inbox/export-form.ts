import { short } from "#lib/format/index.ts";
import { slugField } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { approvedTraceExamples } from "../detail/environment-plan.ts";

interface TraceExport {
    id: string;
}

/**
 * Opens "Export reviewed examples", which downloads the selected approved traces as an
 * environment bundle. Says what is missing instead when no example qualifies.
 */
export function exportTraces(studio: Studio): boolean {
    const approved = approvedTraceExamples(studio.traces.items);
    if (!approved.length) {
        studio.notify(
            "Approve an example with training and evaluation permission first.",
        );
        return false;
    }
    return studio.openForm({
        title: "Export reviewed examples",
        description:
            "Select one workflow with the same data-use permissions. Only approved, unexpired records permitted for training and evaluation can be exported.",
        fields: [
            slugField("name", "Environment name", "reviewed-workflow"),
            {
                name: "trace_ids",
                label: "Approved examples",
                type: "choices",
                options: approved.map((record) => ({
                    value: record.id,
                    label: `${String(record.body.workflow)} · ${record.project} · ${short(record.trace_id)}`,
                })),
            },
            {
                name: "confirm",
                label: "I will manage retention for this downloaded copy",
                type: "checkbox",
                required: true,
            },
            {
                name: "export-note",
                type: "note",
                label: "The export includes reviewed tasks and permission records. Environment build still needs enough independent groups to create training, development and test sets.",
            },
        ],
        submitLabel: "Download examples",
        async onSubmit(values) {
            const ids = Array.isArray(values.trace_ids)
                ? (values.trace_ids as string[])
                : [];
            if (!ids.length)
                throw new Error("Select at least one approved example.");
            const bundle = await studio.post<TraceExport>(
                "/v1/traces/exports",
                { name: values.name, trace_ids: ids },
            );
            const blob = await studio.api<Blob>(
                `/v1/traces/exports/${encodeURIComponent(bundle.id)}`,
                { blob: true },
            );
            studio.saveBlob(blob, `traces-${bundle.id}.zip`);
            studio.notify(
                "Examples downloaded. Unzip and run: faraday env build environment.json tasks.jsonl",
            );
        },
    });
}
