import {
    FormState,
    type FieldSpec,
    type FormValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import {
    draftModels,
    learningDraftModelChoices,
    learningDraftModelHint,
    learningDraftModelValue,
    loadLearningDraftModels,
    manualDraftModel,
    type DraftModels,
    type LocalDraftModel,
} from "./draft-models.ts";
import {
    acceptsDataset,
    preparedFits,
    preparedLabel,
    preparedSources,
    sourceValue,
    startingSpec,
    type DraftRecord,
    type PreparedSource,
} from "./drafts.ts";
import {
    trainingMethod,
    trainingMethodOptions,
    type TrainingMethod,
} from "./methods.ts";
import { openLearningDraft } from "./open.ts";

/** The note the form shows after a failed save, as the draft may have saved anyway. */
export const saveCheckNote =
    "If a response was interrupted, close this form and reopen the saved draft from Drafts before retrying. Your choices remain in this form until you close it.";
import type { LearningDraft } from "./types.ts";

export interface LearningDraftFormOptions {
    /** The method to start with. Defaults to "sft". */
    method?: TrainingMethod;
    /** The prepared dataset or environment to fill in. */
    datasetId?: string;
    /** Edits this draft, saving a new revision of it. */
    previous?: LearningDraft | null;
    /** Propose an exact reviewed dataset for a saved draft without replacing a source. */
    attachDataset?: string;
}

// Loaded on use: open.ts re-exports this module, and its unit tests run without SvelteKit.
async function goToTraining(): Promise<void> {
    const [{ goto }, { resolve }] = await Promise.all([
        import("$app/navigation"),
        import("$app/paths"),
    ]);
    await goto(resolve("/(app)/training"));
}

/** The live value the form sets after a failed save, which shows `saveCheckNote`. */
export const saveCheckKey = "save_check";

const draftNameHint =
    "Start with a lowercase letter. Use up to 20 lowercase letters, numbers and single hyphens between words.";

/** The fields of the learning draft form, before `learningDraftFieldUpdate` patches them. */
export function learningDraftFields(
    spec: DraftRecord["spec"],
    sources: readonly PreparedSource[],
    models: Pick<DraftModels, "catalog">,
): FieldSpec[] {
    return [
        {
            name: "name",
            label: "Draft name",
            placeholder: "stock-decisions",
            hint: "Up to 20 lowercase letters, digits and hyphens.",
            patternHint: draftNameHint,
            value: spec.name ?? "",
            required: true,
            maxLength: 20,
            pattern: "[a-z][a-z0-9]*(?:-[a-z0-9]+)*",
        },
        {
            name: "method",
            label: "How the model learns",
            value: spec.method,
            required: true,
            options: trainingMethodOptions.map((o) => ({
                value: o.method,
                label: o.title,
            })),
        },
        {
            name: "source",
            label: "Reviewed data",
            value: spec.source ? sourceValue(spec.source) : "",
            options: [
                { value: "", label: "Choose later" },
                ...sources.map((s) => ({
                    value: sourceValue(s),
                    label: preparedLabel(s),
                })),
            ],
            hint: "Development and test examples stay out of training.",
        },
        {
            name: "model_choice",
            label: "Base model",
            value: spec.model_choice || "",
            options: learningDraftModelChoices(
                models.catalog,
                spec.method,
                spec.model_choice || "",
            ),
            hint: "Loading models…",
            live: true,
        },
        {
            name: "custom_model_choice",
            label: "Model and revision",
            value: spec.model_choice || "",
            required: true,
            maxLength: 300,
            placeholder: "Model name and exact revision",
        },
        {
            name: "max_steps",
            label: "Maximum training steps",
            type: "number",
            value: spec.max_steps ?? 100,
            notifyOnInput: true,
            min: 1,
            max: 10000,
            step: 1,
            required: true,
            advanced: true,
        },
        {
            name: "save_check_note",
            label: saveCheckNote,
            type: "note",
            hidden: true,
            live: true,
        },
    ];
}

/**
 * Follows the method: its explanation, the data that has its training file, and the base
 * models that support it. The manual model field shows only for a manual choice.
 */
export function learningDraftFieldUpdate(
    sources: readonly PreparedSource[],
    models: Pick<DraftModels, "catalog" | "loading" | "failed" | "local">,
) {
    return (values: FormValues) => {
        const method = String(values.method ?? "sft");
        const selected = String(values.model_choice ?? "");
        const manual = selected === manualDraftModel;
        return {
            method: { hint: trainingMethod(method).text },
            source: {
                options: [
                    { value: "", label: "Choose later" },
                    ...sources
                        .filter((s) => preparedFits(s, method))
                        .map((s) => ({
                            value: sourceValue(s),
                            label: preparedLabel(s),
                        })),
                ],
            },
            model_choice: {
                options: learningDraftModelChoices(
                    models.catalog,
                    method,
                    selected,
                    models.local,
                ),
                hint: learningDraftModelHint(models, method, selected),
            },
            custom_model_choice: {
                hidden: !manual,
                disabled: !manual,
                required: manual,
            },
            save_check_note: { hidden: !values[saveCheckKey] },
        };
    };
}

/** The spec the form saves. Throws when a manual model choice is empty. */
export function learningDraftSpec(values: Record<string, unknown>) {
    const source = values.source ? String(values.source).split(":") : null;
    return {
        name: values.name,
        method: values.method,
        max_steps: values.max_steps,
        source: source ? { kind: source[0], id: source[1] } : null,
        model_choice: learningDraftModelValue(values),
    };
}

/**
 * Opens the form that saves a new learning draft or a draft's new revision. Saving goes
 * to Training's Drafts tab and opens the saved draft. An edit sends the revision it
 * started from, so it cannot overwrite a newer one. Returns false when nothing opened.
 */
export function openNewLearningDraft(
    studio: Studio,
    options: LearningDraftFormOptions = {},
): boolean {
    if (!studio.requireConnection()) return false;
    const { method = "sft", datasetId = "", previous = null } = options;
    const epoch = studio.epoch;
    const id = previous?.id || crypto.randomUUID();
    const sources = preparedSources(studio, datasetId);
    let spec = startingSpec(
        previous as DraftRecord | null,
        sources,
        datasetId,
        method,
    );
    if (options.attachDataset !== undefined) {
        const source = sources.find(
            (s) => s.kind === "datasets" && s.id === options.attachDataset,
        );
        if (!source || !previous || !acceptsDataset(previous, source))
            throw new Error(
                "Reopen this dataset and check the draft's training method.",
            );
        spec = { ...spec, source: { kind: "datasets", id: source.id } };
    }
    const models = draftModels(studio);
    const state = new FormState();
    const current = () =>
        studio.epoch === epoch && studio.connected && studio.form === request;
    let sequence = 0;
    let stepsEdited = Boolean(previous);

    function applyStepLimit() {
        if (stepsEdited) return;
        const local = models.local?.find(
            (m) => m.model_choice === state.values.model_choice,
        );
        if (local) state.values.max_steps = Math.min(100, local.step_limit);
    }

    async function refreshLocal(source: string, method: string) {
        const version = ++sequence;
        models.local = [];
        const selected = sources.find((s) => sourceValue(s) === source);
        if (!selected || !preparedFits(selected, method)) return;
        const query = new URLSearchParams({
            source_kind: selected.kind,
            source_id: selected.id,
            method,
        });
        try {
            const result = await studio.api<{
                choices: LocalDraftModel[];
                dev_groups: number;
                source_id: string;
                source_kind: string;
                method: string;
            }>("/v1/improvements/draft-options?" + query.toString());
            if (
                current() &&
                sequence === version &&
                result.source_kind === selected.kind &&
                result.source_id === selected.id &&
                result.method === method &&
                result.dev_groups >= 2 &&
                Array.isArray(result.choices)
            ) {
                models.local = result.choices;
                applyStepLimit();
            }
        } catch {
            // Managed and manual model selection work without local profiles.
        }
    }

    async function save(values: Record<string, unknown>): Promise<void> {
        if (epoch !== studio.epoch)
            throw new Error("Reconnect before saving this draft.");
        const body = learningDraftSpec(values);
        try {
            const saved = previous
                ? await studio.api<DraftRecord>(
                      `/v1/training-drafts/${encodeURIComponent(id)}`,
                      {
                          method: "PATCH",
                          body: JSON.stringify({
                              expected_digest: previous.digest,
                              spec: body,
                          }),
                      },
                  )
                : await studio.post<DraftRecord>("/v1/training-drafts", {
                      id,
                      spec: body,
                  });
            if (epoch !== studio.epoch) return;
            await studio.refresh();
            if (epoch !== studio.epoch) return;
            studio.managed.tab = "drafts";
            if (studio.page !== "training") await goToTraining();
            if (epoch !== studio.epoch) return;
            openLearningDraft(studio, { id: saved.id, name: saved.spec?.name });
            studio.notify("Learning draft saved.");
        } catch (error) {
            if (epoch === studio.epoch) state.values[saveCheckKey] = true;
            throw error;
        }
    }

    const request: FormRequest = {
        title: previous ? "Edit learning draft" : "New learning draft",
        description: options.attachDataset
            ? "Review the data and choices. Saving updates this draft without starting training or reserving funds."
            : previous?.plan_id
              ? "Save a new revision. The existing job plan and its approval stay unchanged."
              : "Choose a method. You can add data and compute later.",
        fields: learningDraftFields(spec, sources, models),
        state,
        update: learningDraftFieldUpdate(sources, models),
        onChange(name, values) {
            if (!current()) return;
            if (name === "method" || name === "source") {
                void refreshLocal(
                    String(values.source ?? ""),
                    String(values.method),
                );
            }
            if (name === "max_steps") stepsEdited = true;
            if (name === "model_choice") applyStepLimit();
        },
        submitLabel: "Save learning draft",
        onSubmit: (values) => save(values),
    };
    if (!studio.openForm(request)) return false;
    void refreshLocal(spec.source ? sourceValue(spec.source) : "", spec.method);
    void loadLearningDraftModels(studio, models, current);
    return true;
}
