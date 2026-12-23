import { sha256 } from "./files.ts";
import { trainingProfile } from "./managed.ts";
import { runFormDatasets } from "./run-form.ts";
import { managedModelOptions } from "./run-request.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";

// A link can propose bounded recipe settings. The dataset and model must be
// resolved from this signed-in view, never from a URL-provided ID or name.
const numeric = {
    max_steps: [1, 10000],
    lora_rank: [1, 128],
    batch_size: [1, 32],
    gradient_accumulation_steps: [1, 128],
    sample_every_steps: [1, 9999],
    stage_limit_seconds: [60, 900],
    serving_requests: [0, 9900],
} as const;
const flags = [
    "short_answers",
    "order_balance",
    "full_test_split",
    "retry_on_capacity",
];
const digest = (value: unknown): value is string =>
    typeof value === "string" && /^[a-f0-9]{64}$/.test(value);

function validOption(key: string, value: unknown) {
    if (key === "method")
        return ["auto", "sft", "dpo"].some((x) => x === value);
    if (key === "metric")
        return ["exact_match", "json_match", "contains"].some(
            (x) => x === value,
        );
    if (flags.includes(key)) return typeof value === "boolean";
    if (
        !Object.hasOwn(numeric, key) ||
        typeof value !== "number" ||
        !Number.isSafeInteger(value)
    )
        return false;
    const [min, max] = numeric[key as keyof typeof numeric];
    return value >= min && value <= max;
}

export async function resolveReview(studio: Studio, fragment: string) {
    const workspace = studio.workspaceId;
    const tenant = studio.workspace?.tenant;
    const catalog = studio.managed.catalog;
    const profile = trainingProfile(catalog);
    if (
        !tenant ||
        !profile ||
        !catalog?.available ||
        !/^#review=[A-Za-z0-9_-]{1,1500}$/.test(fragment)
    )
        return;
    let data;
    try {
        data = JSON.parse(
            atob(fragment.slice(8).replaceAll("-", "+").replaceAll("_", "/")),
        );
    } catch {
        return;
    }
    if (
        !data ||
        Object.keys(data).sort().join(",") !==
            "id,model,options,source,version" ||
        typeof data.id !== "string" ||
        !/^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/.test(
            data.id,
        ) ||
        !digest(data.source) ||
        !digest(data.model) ||
        !digest(data.version) ||
        !data.options?.method ||
        !Object.entries(data.options).every(([k, v]) => validOption(k, v))
    )
        return;
    const models = managedModelOptions(catalog).filter(
        (m) => m.sha256 === data.model,
    );
    if (models.length !== 1) return;
    const datasets = runFormDatasets(studio, catalog);
    const selectors = await Promise.all(
        datasets.map((d) =>
            sha256(
                new Blob([JSON.stringify([tenant, workspace, profile, d.id])]),
            ),
        ),
    );
    const dataset = datasets[selectors.indexOf(data.source)];
    if (!dataset) return;
    const id: string = data.id;
    const version: string = data.version;
    return {
        profile,
        version,
        modelSHA: models[0].sha256,
        withRetry: data.options.retry_on_capacity === true,
        expectedRequests: data.options.serving_requests as number | undefined,
        label: dataset.name || dataset.id,
        body: {
            ...(data.options as Record<string, unknown>),
            id,
            name: "studio-" + id.slice(0, 8),
            model: models[0].name,
            dataset: dataset.id,
        },
    };
}
