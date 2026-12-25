import { workspacePath } from "#lib/api/fetch.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { ManagedFileInfo } from "./files.ts";

export interface DownloadCommand {
    label: string;
    code: string;
}

interface Weight extends ManagedFileInfo {
    path: string;
}

export class WeightError extends Error {}

type Picker = (options: {
    suggestedName: string;
}) => Promise<FileSystemFileHandle>;
export function diskPicker(): Picker | undefined {
    const host = window as Window & { showSaveFilePicker?: Picker };
    return host.showSaveFilePicker?.bind(host);
}

// Mirror the allowed snapshot path components. Only these literal paths and
// checked digests/sizes may appear in the download command.
function basename(file: Weight) {
    if (
        !/^\/v1\/managed-runs\/[a-f0-9]{32}\/(?:files\/(?:merged|adapter)\/|adapter\/)/.test(
            file.path,
        ) ||
        !file.path
            .slice(1)
            .split("/")
            .every((part) => /^[a-zA-Z0-9_-][a-zA-Z0-9._-]*$/.test(part)) ||
        !/^[a-f0-9]{64}$/.test(file.sha256) ||
        !Number.isSafeInteger(file.bytes) ||
        file.bytes < 1
    )
        throw new WeightError("Reopen the model to verify this file.");
    return file.path.slice(file.path.lastIndexOf("/") + 1);
}

/** POSIX shell. Stage beside the destination and link without replacing an existing file. */
export function weightCommand(file: Weight, workspaceId: string): string {
    const name = basename(file);
    const path = workspacePath(workspaceId, file.path);
    return `(
set -eu
umask 077
out='./${name}'
if [ -e "$out" ] || [ -L "$out" ]; then echo "Choose an empty folder." >&2; exit 1; fi
: "\${FARADAY_API_TOKEN:?Set FARADAY_API_TOKEN}"
url=\${FARADAY_URL%/}
proto='=https'
if printf "%s\\n" "$url" | grep -Eq '^http://(localhost|127[.]0[.]0[.]1|\\[::1\\])(:[0-9]+)?$'; then proto='=http'; fi
tmp=$(mktemp ./.faraday.XXXXXXXX)
trap 'rm -f "$tmp"' EXIT
printf "Authorization: Bearer %s\\n" "$FARADAY_API_TOKEN" |
  curl -q --fail --globoff --proto "$proto" --header @- --max-filesize ${file.bytes} "$url${path}" --output "$tmp"
[ "$(wc -c < "$tmp")" -eq ${file.bytes} ] || { echo "Wrong file size." >&2; exit 1; }
if command -v sha256sum >/dev/null; then sum=$(sha256sum < "$tmp"); else sum=$(shasum -a 256 < "$tmp"); fi
[ "\${sum%% *}" = "${file.sha256}" ] || { echo "Checksum mismatch." >&2; exit 1; }
ln "$tmp" "$out"
echo "Verified $out"
)`;
}

/** The picker must open in the click handler. Closing the writer commits the
 * staged bytes, so check the connection, file and destination before close. */
export async function saveWeight(
    studio: Studio,
    file: Weight,
    choose: Picker,
    signal: AbortSignal,
    current: () => boolean,
    progress: (bytes: number) => void,
) {
    const name = basename(file);
    const { epoch, viewGeneration, workspaceId } = studio;
    const check = () => {
        signal.throwIfAborted();
        if (
            studio.epoch !== epoch ||
            studio.viewGeneration !== viewGeneration ||
            studio.workspaceId !== workspaceId ||
            !current()
        )
            throw new WeightError(
                "The workspace or model changed. Reopen the file.",
            );
    };
    check();
    let handle: FileSystemFileHandle;
    try {
        handle = await choose({ suggestedName: name });
    } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError")
            return false;
        throw error;
    }
    async function checkDestination() {
        if ((await handle.getFile()).size !== 0)
            throw new WeightError(
                "This file already has content. Choose a new filename.",
            );
        check();
    }
    await checkDestination();
    const { sha256 } = await import("@noble/hashes/sha2.js");
    const digest = sha256.create();
    check();
    // Browsers supporting an exclusive writer also prevent concurrent saves to the same path.
    const options = { keepExistingData: false, mode: "exclusive" };
    const writer = await handle.createWritable(options);
    const transfer = new AbortController();
    try {
        check();
        const response = await studio.api<Response>(file.path, {
            raw: true,
            signal: AbortSignal.any([signal, transfer.signal]),
            timeoutMs: 60 * 60 * 1000,
        });
        const length = response.headers.get("Content-Length");
        if (
            response.status !== 200 ||
            !response.body ||
            (length !== null && length !== String(file.bytes))
        )
            throw new WeightError(
                "Unexpected file size. Reopen the model and try again.",
            );
        const reader = response.body.getReader();
        let bytes = 0;
        while (true) {
            check();
            const { done, value } = await reader.read();
            if (done) break;
            check();
            bytes += value.byteLength;
            if (bytes > file.bytes)
                throw new WeightError("The file exceeded its verified size.");
            digest.update(value);
            await writer.write(value);
            progress(bytes);
        }
        const hash = Array.from(digest.digest(), (n) =>
            n.toString(16).padStart(2, "0"),
        ).join("");
        if (bytes !== file.bytes || hash !== file.sha256)
            throw new WeightError(
                "Size or checksum mismatch. Reopen the model and try again.",
            );
        await checkDestination();
        await writer.close();
        return true;
    } catch (error) {
        transfer.abort();
        await writer.abort().catch(() => {});
        throw error;
    } finally {
        digest.destroy();
    }
}
