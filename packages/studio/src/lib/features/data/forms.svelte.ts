import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import { componentSection } from "#lib/forms/component-section.ts";
import { slugField, FormState, type FieldSpec } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import { previewStatus, type BuildPreviewState } from "./build-preview.ts";
import {
    agreedSuggestions,
    buildableSnapshots,
    buildBody,
    importBody,
    importTooLarge,
    mappingRoles,
    sharedFields,
    snapshotOption,
} from "./logic.ts";
import { openArtifact } from "./open.ts";
import type { DataArtifact, SnapshotPreview } from "./types.ts";

async function showData(studio: Studio): Promise<void> {
    if (studio.page !== "data") await goto(resolve("/(app)/data"));
}

/**
 * Creates the synthetic sample source and dataset, then shows them on the Data page's
 * Datasets tab. Sends one request and never retries it. Returns false when Studio is not
 * connected or the connection changed meanwhile.
 */
export async function loadSampleData(studio: Studio): Promise<boolean> {
    if (!studio.requireConnection()) return false;
    const epoch = studio.epoch;
    await studio.post("/v1/data/demo");
    await studio.refresh();
    if (epoch !== studio.epoch) return false;
    studio.dataTab = "datasets";
    studio.filter = "";
    await showData(studio);
    if (epoch !== studio.epoch) return false;
    studio.notify(
        "Sample source and dataset created. Both are labeled synthetic.",
    );
    return true;
}

const evidenceOptions = [
    { value: "synthetic", label: "Synthetic" },
    { value: "customer", label: "Customer" },
];

export const importFields: readonly FieldSpec[] = [
    { ...slugField("name", "Source name"), placeholder: "inventory-export" },
    { ...slugField("project", "Project"), placeholder: "inventory-review" },
    {
        name: "kind",
        label: "Format",
        required: true,
        options: [
            { value: "erp_jsonl", label: "JSONL" },
            { value: "erp_csv", label: "CSV" },
        ],
    },
    {
        name: "id_field",
        label: "Record ID field",
        value: "id",
        required: true,
        maxLength: 200,
    },
    {
        name: "content",
        label: "Records",
        type: "textarea",
        required: true,
        rows: 5,
        placeholder:
            '{"id":"1","input":"Question","expected":"Answer","entity":"part-1"}',
    },
    {
        name: "include_fields",
        label: "Included columns",
        placeholder: "input, expected, entity",
        hint: "Comma-separated top-level columns. Leave empty to keep all columns.",
    },
    {
        name: "evidence_kind",
        label: "Data origin",
        required: true,
        options: evidenceOptions,
    },
    {
        name: "approved_by",
        label: "Approved by",
        required: true,
        maxLength: 160,
        placeholder: "Reviewer identity",
    },
    {
        name: "rights_ref",
        label: "Permission reference",
        required: true,
        maxLength: 1000,
        placeholder: "Approval record or data agreement",
    },
    {
        name: "principals",
        label: "Permitted users or groups",
        required: true,
        placeholder: "inventory-reviewers, data-owner",
        hint: "Comma-separated. Permission metadata is not authentication or proof of legal rights.",
    },
    {
        name: "approved",
        label: "I have approval to use these records for training and evaluation.",
        type: "checkbox",
        required: true,
    },
];

/**
 * Opens the import of an approved JSONL or CSV export, chosen from a file of up to 1 MiB
 * or pasted. The whole request may be up to 2 MiB. Opens the imported source.
 */
export function openImport(studio: Studio): boolean {
    const state = new FormState();
    return studio.openForm({
        title: "Import source",
        description:
            "JSONL or CSV, up to 1 MiB. Import records you have permission to use.",
        fields: importFields,
        state,
        before: componentSection(() => import("./source-file-picker.svelte"), {
            props: () => ({
                onRead(content: string, kind: string) {
                    state.values.content = content;
                    state.values.kind = kind;
                },
            }),
        }),
        submitLabel: "Import source",
        onSubmit: async (values) => {
            const body = importBody(values);
            const tooLarge = importTooLarge(body);
            if (tooLarge) throw new Error(tooLarge);
            const epoch = studio.epoch;
            const source = await studio.post<DataArtifact>(
                "/v1/data/imports",
                body,
            );
            await studio.refresh();
            if (epoch !== studio.epoch) return;
            studio.dataTab = "snapshots";
            await showData(studio);
            if (epoch !== studio.epoch) return;
            openArtifact(studio, {
                kind: "snapshots",
                id: source.id,
                name: source.name,
            });
            studio.notify("Source imported.");
        },
    });
}

const mappingField = (
    name: string,
    label: string,
    value: string,
): FieldSpec => ({ name, label, value, required: true, maxLength: 200 });

const splitSettings = "Split settings";

function buildFields(sources: DataArtifact[], selected: string): FieldSpec[] {
    const chosen = sources.some((a) => a.id === selected)
        ? selected
        : sources[0].id;
    return [
        {
            name: "snapshot_ids",
            label: "Source snapshots",
            type: "choices",
            options: sources.map(snapshotOption),
            value: [chosen],
        },
        { name: "mapping_note", label: "", type: "note", live: true },
        slugField("name", "Dataset name", "workflow-evals"),
        mappingField("input_field", "Input field", "input"),
        mappingField("target_field", "Expected answer field", "expected"),
        mappingField("group_field", "Entity group field", "entity"),
        {
            name: "rejected_field",
            label: "Rejected answer field",
            placeholder: "For DPO or reward training",
            maxLength: 200,
        },
        {
            name: "metric",
            label: "Comparison metric",
            required: true,
            options: [
                { value: "exact_match", label: "Exact text" },
                { value: "json_match", label: "JSON structure" },
            ],
            hint: "Choose JSON structure for object or array answers. Exact text expects nonempty text.",
        },
        {
            name: "train_fraction",
            label: "Training fraction",
            type: "number",
            value: 0.6,
            min: 0.01,
            max: 0.98,
            step: 0.01,
            required: true,
            advanced: true,
        },
        {
            name: "dev_fraction",
            label: "Development fraction",
            type: "number",
            value: 0.2,
            min: 0.01,
            max: 0.98,
            step: 0.01,
            required: true,
            advanced: true,
        },
        {
            name: "split_seed",
            label: "Split seed",
            placeholder: "Automatic",
            hint: "Leave blank for a new split. Reuse the saved seed to keep groups in the same split.",
            maxLength: 100,
            advanced: true,
        },
        {
            name: "split_note",
            label: "The remainder is held out for testing. Use at least three independent groups and distinct prompts.",
            type: "note",
            advanced: true,
        },
    ];
}

const message = (error: unknown) =>
    error instanceof Error ? error.message : String(error);

/**
 * Opens the build of a dataset from imported source snapshots, with `selected` checked
 * or else the first. Each selection reads the sources' previews and fills the mappings
 * they agree on, leaving ambiguous ones blank. Opens the built dataset.
 */
export function openBuild(studio: Studio, selected = ""): boolean {
    if (!studio.requireConnection()) return false;
    const sources = buildableSnapshots(studio.workspace);
    if (!sources.length) {
        studio.notify("Import an ERP source or load the sample first.");
        return false;
    }
    const fields = buildFields(sources, selected);
    const state = new FormState();
    const preview: BuildPreviewState = $state({
        status: "empty",
        message: "",
        fields: [],
        first: null,
    });
    let reading = "";

    async function suggest(): Promise<void> {
        const values = state.values;
        const ids = Array.isArray(values.snapshot_ids)
            ? values.snapshot_ids.map(String)
            : [];
        const key = ids.join(",");
        reading = key;
        if (!ids.length) {
            Object.assign(preview, {
                status: "empty",
                fields: [],
                first: null,
            });
            return;
        }
        preview.status = "loading";
        let previews: SnapshotPreview[];
        try {
            previews = await Promise.all(
                ids.map((id) =>
                    studio.api<SnapshotPreview>(
                        `/v1/data/snapshots/${encodeURIComponent(id)}/preview`,
                    ),
                ),
            );
        } catch (error) {
            if (reading !== key || studio.form !== request) return;
            Object.assign(preview, {
                status: "error",
                message: message(error),
                fields: [],
                first: null,
            });
            return;
        }
        // A preview for an earlier selection must not overwrite a newer one.
        if (reading !== key || studio.form !== request) return;
        const agreed = agreedSuggestions(previews);
        for (const role of mappingRoles) values[role] = agreed[role];
        if (agreed.metric) values.metric = agreed.metric;
        Object.assign(preview, {
            status: "ready",
            fields: sharedFields(previews),
            first: previews[0],
        });
    }

    const request: FormRequest = {
        title: "Build dataset",
        description:
            "Map source fields to training examples. Records from the same entity stay in one split.",
        fields,
        state,
        update: () => ({ mapping_note: { label: previewStatus(preview) } }),
        onChange(name) {
            if (name === "snapshot_ids") return suggest();
        },
        after: componentSection(() => import("./build-preview.svelte"), {
            props: () => ({ preview }),
        }),
        submitLabel: "Build dataset",
        advancedLabel: splitSettings,
        onSubmit: async (values) => {
            const body = buildBody(values);
            const epoch = studio.epoch;
            let dataset: DataArtifact;
            try {
                dataset = await studio.post<DataArtifact>(
                    "/v1/data/datasets",
                    body,
                );
            } catch (error) {
                if (
                    error instanceof Error &&
                    error.message.includes("bounded nonempty text")
                )
                    error.message +=
                        " Choose JSON structure if your expected answers are objects or arrays.";
                throw error;
            }
            await studio.refresh();
            if (epoch !== studio.epoch) return;
            studio.dataTab = "datasets";
            await showData(studio);
            if (epoch !== studio.epoch) return;
            openArtifact(studio, {
                kind: "datasets",
                id: dataset.id,
                name: dataset.name,
            });
            studio.notify("Dataset built and validated.");
        },
    };
    if (!studio.openForm(request)) return false;
    state.seed(fields);
    void suggest();
    return true;
}
