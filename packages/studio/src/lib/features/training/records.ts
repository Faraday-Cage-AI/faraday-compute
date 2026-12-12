import type { Studio } from "#lib/state/studio.svelte.ts";
import type { TrainingRecords } from "./types.ts";

// Past cloud receipts remain distinct from controller-owned runs and live endpoints.
export function newTrainingRecords(): TrainingRecords {
    return { items: [], errors: [], next_cursor: null, error: "" };
}

/** Never rejects. A failed read keeps the last records with an error message. */
export async function readTrainingRecords(
    studio: Studio,
): Promise<TrainingRecords> {
    try {
        const result = await studio.api<TrainingRecords | null>(
            "/v1/training-records?limit=100",
        );
        if (
            result &&
            Array.isArray(result.items) &&
            Array.isArray(result.errors)
        )
            return { ...result, error: "" };
    } catch {
        // Falls through to the saved records below.
    }
    return {
        ...studio.trainingRecords,
        error: "Recorded training could not be refreshed. Showing the last saved state.",
    };
}
