import type { TrainingMethod } from "#lib/features/training/methods.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { managedRunDetail } from "./managed.ts";
import type { LearningDraft, ManagedRun } from "./types.ts";

/**
 * Opens a managed run or inference session. Without the run's name the title and label
 * are fallbacks; the view sets them with `managedRunTitle` and `managedRunLabel`.
 */
export function openManagedRun(
    studio: Studio,
    run: { id: string } & Partial<ManagedRun>,
): void {
    studio.openDetail(managedRunDetail(run));
}

/** Opens a saved learning draft, titled "Learning draft" until its name is known. */
export function openLearningDraft(
    studio: Studio,
    draft: { id: string; name?: string },
): void {
    studio.openDetail({
        key: `learning-draft:${draft.id}`,
        title: draft.name || "Learning draft",
        label: "Learning draft",
        view: "learning-draft",
        params: { id: draft.id },
    });
}

/** The label of a recorded cloud run, such as "tiny · Recorded cloud run". */
export function trainingRecordLabel(model?: string): string {
    return model ? `${model} · Recorded cloud run` : "Recorded cloud run";
}

/** Opens an imported training record. `model` is the record's base model. */
export function openTrainingRecord(
    studio: Studio,
    record: { id: string; name?: string; model?: string },
): void {
    studio.openDetail({
        key: `training-record:${record.id}`,
        title: record.name || "Recorded cloud run",
        label: trainingRecordLabel(record.model),
        view: "training-record",
        params: { id: record.id },
    });
}

export interface ManagedRunFormOptions {
    /** Starts the run from this reviewed draft, which fixes its data, model and method. */
    draft?: LearningDraft | null;
}

/* eslint-disable @typescript-eslint/no-unused-vars -- placeholders until the Training page */

/** Opens the training run form. Returns false when nothing opened. */
export function openManagedRunForm(
    studio: Studio,
    options?: ManagedRunFormOptions,
): boolean {
    throw new Error("The training run form lands with the Training page.");
}

export interface LearningDraftFormOptions {
    /** The method to start with. Defaults to "sft". */
    method?: TrainingMethod;
    /** The prepared dataset or environment to fill in. */
    datasetId?: string;
    /** Edits this draft, saving a new revision of it. */
    previous?: LearningDraft | null;
}

/** Opens the form that saves a new learning draft or a draft's new revision. */
export function openNewLearningDraft(
    studio: Studio,
    options?: LearningDraftFormOptions,
): boolean {
    throw new Error("The learning draft form lands with the Training page.");
}

/* eslint-enable @typescript-eslint/no-unused-vars */
