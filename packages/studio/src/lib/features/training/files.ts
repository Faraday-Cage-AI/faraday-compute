import { workspacePath } from "#lib/api/fetch.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";

/** Files above this size get a download command instead of a browser download. */
export const managedDownloadLimit = 32 * 1048576;

/** A file the verified model manifest lists. */
export interface ManagedFileInfo {
    sha256: string;
    bytes: number;
}

/** Files of one part of the exported weights, by name relative to that part. */
export interface ManagedFileSet {
    files: Record<string, ManagedFileInfo>;
    [key: string]: unknown;
}

/** What `GET /v1/managed-runs/{id}/artifact` returns: the run's verified model manifest. */
export interface ManagedArtifact {
    /** The merged model, served under "merged/". */
    model: ManagedFileSet;
    /** The LoRA adapter, served under "adapter/". */
    adapter: ManagedFileSet;
    kind?: string;
    sha256?: string;
    [key: string]: unknown;
}

export type ManagedFileGroupName = "merged" | "adapter";

/** One downloadable file of the manifest. */
export interface ManagedFile {
    group: ManagedFileGroupName;
    /** The name within its group, which may contain "/". */
    name: string;
    /** "<group>/<name>", the path under `/v1/managed-runs/{id}/files/`. */
    path: string;
    sha256: string;
    bytes: number;
}

export interface ManagedFileGroup {
    label: "Merged model" | "LoRA adapter";
    group: ManagedFileGroupName;
    files: ManagedFile[];
}

/** A run's model files, grouped as Studio lists them. */
export interface ManagedFiles {
    runId: string;
    manifest: ManagedArtifact;
    groups: ManagedFileGroup[];
}

const groups = [
    { label: "Merged model", group: "merged", key: "model" },
    { label: "LoRA adapter", group: "adapter", key: "adapter" },
] as const;

const cacheKey = "training.managedFiles";

// Downloads are only offered for files of a manifest loaded on this connection.
function manifests(studio: Studio): Record<string, ManagedArtifact> {
    return studio.connectionState<Record<string, ManagedArtifact>>(
        cacheKey,
        () => ({}),
    );
}

const validInfo = (info: unknown): info is ManagedFileInfo => {
    const i = info as Partial<ManagedFileInfo> | null;
    return Boolean(
        i &&
        typeof i.sha256 === "string" &&
        /^[a-f0-9]{64}$/.test(i.sha256) &&
        Number.isInteger(i.bytes) &&
        (i.bytes as number) >= 0,
    );
};

function validManifest(manifest: unknown): manifest is ManagedArtifact {
    const m = manifest as Partial<ManagedArtifact> | null;
    return Boolean(
        m &&
        groups.every(({ key }) => {
            const files = m[key]?.files;
            return (
                typeof files === "object" &&
                files !== null &&
                Object.values(files).every(validInfo)
            );
        }),
    );
}

/** The manifest entry `path` names, or undefined when the manifest does not list it. */
function listed(
    manifest: ManagedArtifact | undefined,
    path: string,
): ManagedFileInfo | undefined {
    const [prefix, ...parts] = path.split("/");
    const key = groups.find((g) => g.group === prefix)?.key;
    const files = key ? manifest?.[key]?.files : undefined;
    const name = parts.join("/");
    return files && Object.hasOwn(files, name) ? files[name] : undefined;
}

function fileList(manifest: ManagedArtifact): ManagedFileGroup[] {
    return groups.map(({ label, group, key }) => ({
        label,
        group,
        files: Object.entries(manifest[key].files).map(([name, info]) => ({
            group,
            name,
            path: `${group}/${name}`,
            sha256: info.sha256,
            bytes: info.bytes,
        })),
    }));
}

/**
 * Reads a run's verified model manifest and lists its merged model and adapter files.
 * Only files listed by the manifest loaded last for the run can be downloaded.
 */
export async function loadManagedFiles(
    studio: Studio,
    runId: string,
): Promise<ManagedFiles> {
    const manifest = await studio.api<unknown>(
        `/v1/managed-runs/${encodeURIComponent(runId)}/artifact`,
    );
    if (!validManifest(manifest))
        throw new Error("Model files could not be verified. Reopen the run.");
    manifests(studio)[runId] = manifest;
    return { runId, manifest, groups: fileList(manifest) };
}

/** The file's API path, with each name segment encoded. */
export function managedFilePath(
    runId: string,
    file: Pick<ManagedFile, "path">,
) {
    return `/v1/managed-runs/${encodeURIComponent(runId)}/files/${file.path.split("/").map(encodeURIComponent).join("/")}`;
}

/** A command that downloads a large file to disk with the person's API access. */
export function managedDownloadCommand(
    runId: string,
    file: Pick<ManagedFile, "path" | "sha256">,
    workspaceId: string,
): string {
    return `curl --fail --header "Authorization: Bearer $FARADAY_API_TOKEN" "$FARADAY_URL${workspacePath(workspaceId, managedFilePath(runId, file))}" --output model-file\n# SHA-256: ${file.sha256}`;
}

export async function sha256(blob: Blob): Promise<string> {
    const digest = await crypto.subtle.digest(
        "SHA-256",
        await blob.arrayBuffer(),
    );
    return [...new Uint8Array(digest)]
        .map((n) => n.toString(16).padStart(2, "0"))
        .join("");
}

/**
 * Downloads one model file and saves it only when its size and SHA-256 match the loaded
 * manifest. Rejects files the manifest does not list and files over
 * `managedDownloadLimit`, which need `managedDownloadCommand`. Saves nothing when the
 * connection changed or another view opened meanwhile.
 */
export async function downloadManagedFile(
    studio: Studio,
    runId: string,
    file: Pick<ManagedFile, "path">,
): Promise<void> {
    const epoch = studio.epoch;
    const generation = studio.viewGeneration;
    const current = () =>
        epoch === studio.epoch && generation === studio.viewGeneration;
    const info = listed(manifests(studio)[runId], file.path);
    if (!info) throw new Error("File is not in the verified model manifest.");
    if (info.bytes > managedDownloadLimit)
        throw new Error(
            "This file is too large to download here. Use its download command.",
        );
    const blob = await studio.api<Blob>(managedFilePath(runId, file), {
        blob: true,
        timeoutMs: 120000,
    });
    if (!current()) return;
    const digest = await sha256(blob);
    if (!current()) return;
    if (blob.size !== info.bytes || digest !== info.sha256)
        throw new Error(
            "Downloaded file failed verification. Nothing was saved.",
        );
    studio.saveBlob(blob, file.path.split("/").at(-1) ?? "model-file");
}

/** Saves the run's current model manifest as "<id>-manifest.json". */
export async function downloadManagedManifest(
    studio: Studio,
    runId: string,
): Promise<void> {
    const epoch = studio.epoch;
    const generation = studio.viewGeneration;
    const manifest = await studio.api(
        `/v1/managed-runs/${encodeURIComponent(runId)}/artifact`,
    );
    if (epoch !== studio.epoch || generation !== studio.viewGeneration) return;
    studio.saveJson(manifest, `${runId}-manifest.json`);
}
