import { ApiError } from "#lib/api/index.ts";
import type { DraftRecord } from "./drafts.ts";
import type { LearningDraft } from "./types.ts";
import { learningDraftModelValue } from "./draft-models.ts";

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

/** A gateway can drop the reply after the server committed the revision. */
export function uncertainSave(error: unknown): boolean {
    return (
        error instanceof ApiError &&
        !error.notAccepted &&
        (error.status === undefined ||
            error.status >= 500 ||
            error.status === 408)
    );
}

/** A replayed create can return a later revision. Never accept it as our save. */
export function matchesSave(
    record: DraftRecord | null | undefined,
    tenant: string,
    id: string,
    previous: LearningDraft | null,
    spec: ReturnType<typeof learningDraftSpec>,
): record is DraftRecord {
    if (
        !record ||
        record.id !== id ||
        record.tenant !== tenant ||
        (previous && !previous.revision) ||
        record.revision !== (previous?.revision ?? 0) + 1 ||
        record.previous_digest !== (previous?.digest ?? null) ||
        record.digest === previous?.digest ||
        typeof record.digest !== "string" ||
        !/^[a-f0-9]{64}$/.test(record.digest)
    )
        return false;
    const saved = record.spec;
    return (
        !!saved &&
        saved.name === spec.name &&
        saved.method === spec.method &&
        saved.max_steps === spec.max_steps &&
        saved.model_choice === spec.model_choice &&
        Object.keys(saved).length === Object.keys(spec).length &&
        (spec.source === null
            ? saved.source === null && record.source === null
            : saved.source?.kind === spec.source.kind &&
              saved.source.id === spec.source.id &&
              Object.keys(saved.source).length === 2 &&
              record.source?.kind === spec.source.kind &&
              record.source.id === spec.source.id)
    );
}
