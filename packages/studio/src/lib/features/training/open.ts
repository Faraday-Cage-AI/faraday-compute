import type { Studio } from "#lib/state/studio.svelte.ts";
import { managedRunDetail } from "./managed.ts";
import type { ManagedRun } from "./types.ts";

/**
 * Opens a managed run or inference session. Without the run's name the title and label
 * are fallbacks; the view sets them with `managedRunTitle` and `managedRunLabel`.
 */
export function openManagedRun(
    studio: Studio,
    run: { id: string } & Partial<ManagedRun>,
    section?: "charges" | "budget",
): void {
    const detail = managedRunDetail(run);
    if (section) detail.params = { ...detail.params, section };
    studio.openDetail(detail);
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

export {
    openNewLearningDraft,
    type LearningDraftFormOptions,
} from "./draft-form.ts";
export { openManagedRunForm, type ManagedRunFormOptions } from "./run-form.ts";
