import type { Studio } from "#lib/state/studio.svelte.ts";
import type { ManagedCatalog, ManagedCatalogModel } from "./types.ts";

/** The base model choice that reveals the "Model and revision" field. */
export const manualDraftModel = "__manual__";

export interface DraftModelOption {
    value: string;
    label: string;
}

/**
 * The base models a learning draft can choose for `method`: "Choose later", the catalog's
 * chat models with the method enabled, the saved choice when the catalog lacks it, and
 * "Enter a model manually…".
 */
export function learningDraftModelChoices(
    catalog: Pick<ManagedCatalog, "models"> | null | undefined,
    method: string,
    selected = "",
    local: LocalDraftModel[] = [],
): DraftModelOption[] {
    const models = ((catalog?.models ?? []) as ManagedCatalogModel[]).filter(
        (m) => m.kind === "causal-lm" && m.methods?.includes(method),
    );
    return [
        { value: "", label: "Choose later" },
        ...local.map((m) => ({
            value: m.model_choice,
            label: m.model_choice + " · Local trials",
        })),
        ...models
            .filter((m) => !local.some((c) => c.model_choice === m.name))
            .map((m) => ({ value: m.name, label: m.name })),
        ...(selected &&
        selected !== manualDraftModel &&
        !models.some((m) => m.name === selected) &&
        !local.some((c) => c.model_choice === selected)
            ? [{ value: selected, label: `${selected} · Saved choice` }]
            : []),
        { value: manualDraftModel, label: "Enter a model manually…" },
    ];
}

/** The model choice to save: null for "Choose later". Throws for an empty manual entry. */
export function learningDraftModelValue(values: {
    model_choice?: unknown;
    custom_model_choice?: unknown;
}): string | null {
    const manual = values.model_choice === manualDraftModel;
    const value = String(
        (manual ? values.custom_model_choice : values.model_choice) ?? "",
    ).trim();
    if (manual && !value)
        throw new Error("Enter a model and revision, or select Choose later.");
    return value || null;
}

/** The model catalog a draft form reads, kept for the connection. */
export interface LocalDraftModel {
    model_choice: string;
    step_limit: number;
    trial_limit: number;
}

export interface DraftModels {
    local?: LocalDraftModel[];
    catalog: ManagedCatalog | null;
    loading: boolean;
    failed: boolean;
    /** Increments with every load, so only the latest one applies. */
    load: number;
}

/** The connection's draft model state. Reconnecting starts a fresh one. */
export function draftModels(studio: Studio): DraftModels {
    return studio.connectionState<DraftModels>("training.draftModels", () => ({
        catalog: null,
        loading: false,
        failed: false,
        load: 0,
    }));
}

/**
 * The status under the base model select, or empty. It says when models are loading,
 * failed to load or are offline, and when the selection needs attention.
 */
export function learningDraftModelHint(
    models: Pick<DraftModels, "catalog" | "loading" | "failed" | "local">,
    method: string,
    selected: string,
): string {
    const local = models.local?.find((m) => m.model_choice === selected);
    if (local)
        return `Local worker · Up to ${local.trial_limit} trials, ${local.step_limit} steps each.`;
    if (models.local?.length && !selected)
        return "Choose a local model to try this data without setting up cloud compute.";
    const choices = learningDraftModelChoices(models.catalog, method, selected);
    const model = (
        (models.catalog?.models ?? []) as ManagedCatalogModel[]
    ).find((m) => m.name === selected);
    const compatible =
        model?.kind === "causal-lm" && model.methods?.includes(method);
    if (models.loading) return "Loading models…";
    if (models.failed)
        return "Models couldn’t be loaded. You can still save your draft.";
    if (selected === manualDraftModel)
        return "Enter a model and revision. Registration is checked before training.";
    if (selected && !compatible)
        return "Saved choice isn’t registered for this method. Choose another model before a managed run.";
    if (choices.length === 2)
        return "Models can be added later. Save without choosing one, or enter a model manually.";
    if (!models.catalog?.available)
        return "Compute is offline. You can still choose a model and save.";
    return "";
}

/**
 * Reads the model catalog for the open draft form. A response applies only while
 * `current()` holds and no later load started; it never changes the form's values.
 */
export async function loadLearningDraftModels(
    studio: Studio,
    models: DraftModels,
    current: () => boolean,
): Promise<void> {
    const load = ++models.load;
    models.catalog = studio.managed.catalog ?? models.catalog;
    models.loading = true;
    models.failed = false;
    const applies = () => load === models.load && current();
    try {
        const catalog = await studio.api<ManagedCatalog>(
            "/v1/managed-runs/catalog",
        );
        if (!applies()) return;
        if (!Array.isArray(catalog?.models))
            throw new Error("Malformed catalog");
        models.catalog = catalog;
        studio.managed.catalog = catalog;
    } catch {
        if (!applies()) return;
        models.failed = true;
    }
    models.loading = false;
}
