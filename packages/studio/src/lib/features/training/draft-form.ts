import type { Studio } from "#lib/state/studio.svelte.ts";
import type { TrainingMethod } from "./methods.ts";
import type { LearningDraft } from "./types.ts";

export interface LearningDraftFormOptions {
    /** The method to start with. Defaults to "sft". */
    method?: TrainingMethod;
    /** The prepared dataset or environment to fill in. */
    datasetId?: string;
    /** Edits this draft, saving a new revision of it. */
    previous?: LearningDraft | null;
}

/* eslint-disable @typescript-eslint/no-unused-vars -- placeholder until the Training page */
/** Opens the form that saves a new learning draft or a draft's new revision. */
export function openNewLearningDraft(
    studio: Studio,
    options?: LearningDraftFormOptions,
): boolean {
    throw new Error("The learning draft form lands with the Training page.");
}
/* eslint-enable @typescript-eslint/no-unused-vars */
