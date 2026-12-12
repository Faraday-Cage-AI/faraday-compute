import { slugField, type FieldSpec } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";

/** The fields of the "Add compute setup" form. */
export function profileFields(): FieldSpec[] {
    const fields: FieldSpec[] = [
        slugField("name", "Setup name"),
        { name: "storage_class", label: "Storage class", required: true },
    ];
    for (const [name, label] of [
        ["training_image", "Training image"],
        ["evaluation_image", "Evaluation image"],
        ["serving_image", "Serving image"],
    ])
        fields.push({
            name,
            label,
            placeholder: "private-registry/image@sha256:…",
            hint: "Use an image you built and pinned. Leave unused workload types empty.",
        });
    for (const [name, label, value] of [
        ["weights_gib", "Model volume size (GiB)", 100],
        ["dataset_gib", "Dataset volume size (GiB)", 10],
        ["output_gib", "Output volume size (GiB)", 100],
    ] as const)
        fields.push({
            name,
            label,
            value,
            type: "number",
            min: 1,
            max: 16384,
            required: true,
            advanced: true,
        });
    return fields;
}

/** Opens the form that saves a reusable compute setup. It creates no cloud resources. */
export function openNewProfile(studio: Studio): boolean {
    const context = studio.workspace?.cluster_context;
    return studio.openForm({
        title: "Add compute setup",
        description: `Saved for ${context || "the operator's explicit context"}. This stores configuration only. It creates no cloud resources.`,
        fields: profileFields(),
        submitLabel: "Save setup",
        async onSubmit(values) {
            await studio.post("/v1/cluster/profiles", values);
            await studio.refresh();
            studio.notify("Compute setup saved.");
        },
    });
}
