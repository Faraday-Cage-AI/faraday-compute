import { fieldList } from "./logic.ts";
import type { PreviewField, SnapshotPreview } from "./types.ts";

/** What the build form knows about the selected sources' fields. */
export interface BuildPreviewState {
    status: "empty" | "loading" | "ready" | "error";
    /** Why the previews could not be read. */
    message: string;
    /** Fields every selected source has. */
    fields: PreviewField[];
    /** The first selected source's preview. */
    first: SnapshotPreview | null;
}

/** The note under the source choices. */
export function previewStatus(preview: BuildPreviewState): string {
    if (preview.status === "empty")
        return "Select a source to preview its fields.";
    if (preview.status === "loading") return "Reading source fields…";
    if (preview.status === "error")
        return `Source fields could not be read: ${preview.message}`;
    const fields = preview.fields.length
        ? ` Shared fields: ${fieldList(preview.fields)}.`
        : " The selected sources share no fields.";
    return `Suggested from up to 50 records per source. Review each field, especially the entity group.${fields}`;
}
