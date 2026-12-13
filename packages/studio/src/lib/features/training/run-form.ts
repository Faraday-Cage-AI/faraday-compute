import type { Studio } from "#lib/state/studio.svelte.ts";
import type { LearningDraft } from "./types.ts";

export interface ManagedRunFormOptions {
    /** Starts the run from this reviewed draft, which fixes its data, model and method. */
    draft?: LearningDraft | null;
}

/* eslint-disable @typescript-eslint/no-unused-vars -- placeholder until the Training page */
/** Opens the training run form. Returns false when nothing opened. */
export function openManagedRunForm(
    studio: Studio,
    options?: ManagedRunFormOptions,
): boolean {
    throw new Error("The training run form lands with the Training page.");
}
/* eslint-enable @typescript-eslint/no-unused-vars */
