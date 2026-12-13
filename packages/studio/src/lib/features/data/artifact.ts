import type { Studio } from "#lib/state/studio.svelte.ts";
import { artifactFilePath, sha256 } from "./logic.ts";
import type { ArtifactManifest } from "./types.ts";

/** Which artifact a detail view shows. */
export interface ArtifactRef {
    kind: string;
    id: string;
}

export const manifestFile = "manifest.json";

/** Reads an artifact's manifest. The server verifies the manifest and every file hash first. */
export function loadArtifact(
    studio: Studio,
    ref: ArtifactRef,
): Promise<ArtifactManifest> {
    return studio.api<ArtifactManifest>(
        `/v1/data/artifacts/${encodeURIComponent(ref.kind)}/${encodeURIComponent(ref.id)}`,
    );
}

/** The files a person can download: the manifest first, then the files it lists. */
export function artifactFiles(manifest: ArtifactManifest): string[] {
    return [manifestFile, ...Object.keys(manifest.files ?? {})];
}

/**
 * Downloads one file of the loaded manifest. A listed file is saved only when its SHA-256
 * matches the manifest. Saves nothing once `current()` turns false, such as after the
 * connection changed or another record opened.
 */
export async function downloadArtifactFile(
    studio: Studio,
    ref: ArtifactRef,
    manifest: ArtifactManifest,
    filename: string,
    current: () => boolean,
): Promise<void> {
    const listed = Object.hasOwn(manifest.files ?? {}, filename);
    if (filename !== manifestFile && !listed)
        throw new Error("File is not in the verified manifest.");
    const blob = await studio.api<Blob>(
        artifactFilePath(ref.kind, ref.id, filename),
        { blob: true, timeoutMs: 120000 },
    );
    if (!current()) return;
    if (listed) {
        const digest = await sha256(blob);
        if (!current()) return;
        if (digest !== manifest.files[filename])
            throw new Error(
                "Downloaded file failed verification. Nothing was saved.",
            );
    }
    studio.saveBlob(blob, filename);
}
