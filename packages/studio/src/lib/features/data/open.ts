import type { Studio } from "#lib/state/studio.svelte.ts";

/** The detail label of a data artifact kind, such as "Dataset". */
export function artifactLabel(kind: string): string {
    return kind === "datasets" ? "Dataset" : "Source snapshot";
}

/** The detail title from an artifact's manifest: its source or spec name. */
export function artifactTitle(manifest: {
    source?: { name?: string } | null;
    spec?: { name?: string } | null;
}): string {
    return manifest.source?.name || manifest.spec?.name || "Artifact";
}

/** Opens a dataset or source snapshot, titled "Artifact" until its name is known. */
export function openArtifact(
    studio: Studio,
    ref: { kind: string; id: string; name?: string },
): void {
    studio.openDetail({
        key: `artifact:${ref.kind}:${ref.id}`,
        title: ref.name || "Artifact",
        label: artifactLabel(ref.kind),
        view: "artifact",
        params: { kind: ref.kind, id: ref.id },
    });
}
