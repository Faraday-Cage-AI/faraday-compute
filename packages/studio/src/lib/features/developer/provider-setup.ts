import {
    FormState,
    slugField,
    type FieldPatch,
    type FieldSpec,
    type FieldValues,
    type FormValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type {
    ComparisonConfiguration,
    ProviderCatalog,
    ProviderPreset,
} from "./types.ts";

/** Most models a comparison can have. Every slot's fields exist so hidden choices are kept. */
export const providerSlots = 5;

/** The detail view that shows a validated configuration. */
export const providerConfigurationView = "provider-configuration";

const targetKeys = [
    "name",
    "provider",
    "model",
    "model_revision",
    "region",
    "base_url",
    "api_key_env",
    "completion_limit_parameter",
] as const;

const limitFields: FieldSpec[] = [
    {
        name: "max_tokens",
        label: "Max output tokens per request",
        type: "number",
        value: 512,
        min: 1,
        max: 8192,
        required: true,
        advanced: true,
    },
    {
        name: "timeout_seconds",
        label: "Timeout per request (seconds)",
        type: "number",
        value: 30,
        min: 1,
        max: 120,
        required: true,
        advanced: true,
    },
    {
        name: "min_score",
        label: "Minimum passing score",
        type: "number",
        value: 0.9,
        min: 0,
        max: 1,
        step: 0.01,
        required: true,
        advanced: true,
    },
    {
        name: "max_regression",
        label: "Allowed score drop against reference",
        type: "number",
        value: 0,
        min: 0,
        max: 1,
        step: 0.01,
        required: true,
        advanced: true,
    },
];

export const groupLegend = (i: number) =>
    i === 0 ? "Reference model" : `Candidate ${i}`;

function slotFields(catalog: ProviderCatalog, i: number): FieldSpec[] {
    const group = groupLegend(i);
    const options = "Request options";
    const fields: FieldSpec[] = [
        {
            name: `provider_${i}`,
            label: "Provider",
            value: i === 0 ? "together" : "custom",
            required: true,
            options: catalog.providers.map((p) => ({
                value: p.id,
                label: p.name,
            })),
        },
        slugField(
            `name_${i}`,
            "Report name",
            i === 0 ? "reference" : `candidate-${i}`,
        ),
        {
            name: `model_${i}`,
            label: "Model ID",
            required: true,
            maxLength: 200,
            hint: "Use the exact model ID accepted by this endpoint.",
        },
        {
            name: `model_revision_${i}`,
            label: "Model revision",
            required: true,
            maxLength: 200,
            hint: "Record the version or deployment revision. A model alias does not pin a version.",
        },
        {
            name: `region_${i}`,
            label: "AWS region",
            required: true,
            placeholder: "us-east-1",
            maxLength: 40,
        },
        {
            name: `base_url_${i}`,
            label: "Base URL",
            type: "url",
            required: true,
            placeholder: "https://model.example.com/v1",
            maxLength: 2000,
        },
        {
            name: `api_key_env_${i}`,
            label: "Credential variable name",
            required: true,
            value: "PRIVATE_MODEL_API_KEY",
            pattern: "[A-Z][A-Z0-9_]{0,100}",
            hint: "An environment-variable name, never the API key itself.",
        },
        { name: `provider_note_${i}`, label: "", type: "note" },
        {
            name: `completion_limit_parameter_${i}`,
            label: "Token limit parameter",
            value: "",
            options: [
                { value: "", label: "Provider default" },
                "max_tokens",
                "max_completion_tokens",
            ],
            advanced: options,
        },
        {
            name: `sampling_${i}`,
            label: "Sampling",
            required: true,
            value: "zero",
            options: [
                { value: "zero", label: "Temperature 0" },
                {
                    value: "default",
                    label: "Omit temperature (provider default)",
                },
            ],
            advanced: options,
        },
    ];
    return fields.map((field) => ({ ...field, group }));
}

/** Every field of the setup form: the model count, five model groups and the limits. */
export function providerFields(catalog: ProviderCatalog): FieldSpec[] {
    return [
        {
            name: "target_count",
            label: "Models to compare",
            type: "number",
            value: 2,
            options: [2, 3, 4, 5].map((n) => ({
                value: n,
                label: `${n} models`,
            })),
            required: true,
        },
        ...Array.from({ length: providerSlots }, (_, i) =>
            slotFields(catalog, i),
        ).flat(),
        ...limitFields,
    ];
}

const slotOf = (name: string) => /_(\d)$/.exec(name)?.[1];

function preset(
    catalog: ProviderCatalog,
    id: unknown,
): ProviderPreset | undefined {
    return catalog.providers.find((p) => p.id === id);
}

/** The guidance under a model's fields for its chosen provider. */
export function providerNote(catalog: ProviderCatalog, id: unknown): string {
    const found = preset(catalog, id);
    if (!found) return "";
    return (
        found.note +
        (found.id !== "custom"
            ? ` Credential variable: ${found.api_key_env}.`
            : "")
    );
}

/**
 * Shows the groups of the chosen number of models, and in each only the fields its
 * provider uses: a region for Bedrock, a base URL and credential variable for custom
 * endpoints. Hidden fields keep their values.
 */
export function providerFieldUpdate(
    catalog: ProviderCatalog,
    values: FormValues,
): Record<string, FieldPatch> {
    const count = Number(values.target_count) || 2;
    const patches: Record<string, FieldPatch> = {};
    for (let i = 0; i < providerSlots; i++) {
        const active = i < count;
        const provider = values[`provider_${i}`];
        const shown: Record<string, boolean> = {
            [`region_${i}`]: provider === "bedrock",
            [`base_url_${i}`]: provider === "custom",
            [`api_key_env_${i}`]: provider === "custom",
        };
        for (const field of [
            "provider",
            "name",
            "model",
            "model_revision",
            "region",
            "base_url",
            "api_key_env",
            "provider_note",
            "completion_limit_parameter",
            "sampling",
        ]) {
            const name = `${field}_${i}`;
            patches[name] = { hidden: !active || shown[name] === false };
        }
        patches[`provider_note_${i}`].label = providerNote(catalog, provider);
    }
    return patches;
}

/**
 * After a provider changes, picks the sampling its preset expects: providers that use JSON
 * actions omit the temperature.
 */
export function providerChanged(
    catalog: ProviderCatalog,
    name: string,
    values: FormValues,
): void {
    const slot = slotOf(name);
    if (slot === undefined || name !== `provider_${slot}`) return;
    const found = preset(catalog, values[name]);
    if (!found) return;
    values[`sampling_${slot}`] =
        found.workflow_protocol === "json_actions" ? "default" : "zero";
}

/** The `POST /v1/providers/configuration` body. Holds variable names, never credential values. */
export function providerConfigurationRequest(values: FieldValues) {
    const count = Number(values.target_count);
    const targets = Array.from({ length: count }, (_, i) => {
        const target: Record<string, unknown> = {};
        for (const key of targetKeys)
            if (values[`${key}_${i}`] !== undefined)
                target[key] = values[`${key}_${i}`];
        target.temperature = values[`sampling_${i}`] === "zero" ? 0 : null;
        return target;
    });
    return {
        source_target: targets[0]?.name,
        targets,
        ...Object.fromEntries(
            limitFields.map((field) => [field.name, values[field.name]]),
        ),
    };
}

/**
 * Opens the model provider setup form, which downloads a validated `targets.json` and
 * never sends credential values or provider requests. Opens nothing while Studio is not
 * connected.
 */
export async function openProviderSetup(studio: Studio): Promise<void> {
    if (!studio.requireConnection()) return;
    const epoch = studio.epoch;
    const catalog = await studio.api<ProviderCatalog>("/v1/providers");
    if (studio.epoch !== epoch) return;
    // Editing leaves the old preview behind; only a new validated configuration can be downloaded.
    studio.closeDetail();
    studio.providerConfiguration = null;
    const state = new FormState((studio.providerDraft ?? {}) as FormValues);
    const remember = () => {
        if (studio.epoch === epoch) studio.providerDraft = { ...state.values };
    };
    studio.openForm({
        title: "Set up model providers",
        description:
            "The first model is your reference. Choices stay in this tab until you reload or disconnect. Setup makes no provider requests.",
        fields: providerFields(catalog),
        state,
        kind: "provider-setup",
        submitLabel: "Review configuration",
        advancedLabel: "Comparison limits & quality checks",
        update: (values) => providerFieldUpdate(catalog, values),
        onChange: (name, values) => {
            providerChanged(catalog, name, values);
            remember();
        },
        onClose: remember,
        onSubmit: async (values) => {
            remember();
            const configuration = await studio.post<ComparisonConfiguration>(
                "/v1/providers/configuration",
                providerConfigurationRequest(values),
            );
            if (studio.epoch !== epoch) return;
            studio.providerConfiguration = configuration;
            studio.openDetail({
                key: providerConfigurationView,
                view: providerConfigurationView,
                title: "Your comparison configuration",
                label: "Ready to download",
            });
        },
    });
}

/** Downloads the validated configuration as `targets.json`, ending with a newline. */
export function downloadProviderConfiguration(studio: Studio): void {
    if (studio.providerConfiguration)
        studio.saveJson(studio.providerConfiguration, "targets.json", {
            newline: true,
        });
}
