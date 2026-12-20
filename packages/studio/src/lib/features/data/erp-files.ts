import { identifyTasks, taskFromFiles, type ErpTask } from "./erp-bench.ts";

export type DropSource = File | FileSystemDirectoryEntry;
export type UploadSource = DropSource | File[];
export function droppedSource(data: DataTransfer): DropSource | undefined {
    if (data.files.length !== 1) return;
    const entry = data.items?.[0]?.webkitGetAsEntry?.();
    return entry?.isDirectory
        ? (entry as FileSystemDirectoryEntry)
        : data.files[0];
}

const maxEntries = 12000;
const mib = 1024 * 1024;
const files = [
    "task.toml",
    "instruction.md",
    "environment/scenario_data.json",
    "solution/optimal_plan.json",
];
const limits = [8192, 16384, 160 * 1024, 64 * 1024];
export type ImportProgress = { done: number; total: number };
export type ImportOptions = {
    signal?: AbortSignal;
    onProgress?: (progress: ImportProgress) => void;
};
type Part = () => Promise<Blob | Uint8Array>;
type Collect = (path: string, read: Part) => void;
class FormatError extends Error {}

async function walk(
    folder: FileSystemDirectoryEntry,
    collect: Collect,
    signal?: AbortSignal,
) {
    let count = 0;
    async function visit(
        dir: FileSystemDirectoryEntry,
        path: string,
        depth: number,
    ) {
        if (depth > 8)
            throw new FormatError("Choose the ERP-Bench folder directly.");
        const reader = dir.createReader();
        // Chromium can return only the first 100 entries in a single call.
        for (;;) {
            signal?.throwIfAborted();
            const batch = await new Promise<FileSystemEntry[]>(
                (resolve, reject) => reader.readEntries(resolve, reject),
            );
            signal?.throwIfAborted();
            if (!batch.length) break;
            for (const item of batch) {
                if (++count > maxEntries)
                    throw new FormatError(
                        "Choose a smaller folder (up to 12,000 entries).",
                    );
                if (item.name.startsWith(".") || item.name === "__MACOSX")
                    continue;
                const key = path + "/" + item.name;
                if (item.isDirectory)
                    await visit(
                        item as FileSystemDirectoryEntry,
                        key,
                        depth + 1,
                    );
                else if (item.isFile)
                    collect(
                        key,
                        () =>
                            new Promise<File>((resolve, reject) =>
                                (item as FileSystemFileEntry).file(
                                    resolve,
                                    reject,
                                ),
                            ),
                    );
            }
        }
    }
    await visit(folder, folder.name, 1);
}

export async function readErpDataset(
    source: UploadSource,
    { signal, onProgress }: ImportOptions = {},
) {
    signal?.throwIfAborted();
    const folders = new Map<string, Map<string, Part>>();
    let total = 0,
        count = 0;
    function collect(path: string, read: Part) {
        signal?.throwIfAborted();
        if (++count > maxEntries)
            throw new FormatError("Choose at most 12,000 files.");
        const pieces = path.split("/");
        if (
            path.length > 1024 ||
            path.includes("\\") ||
            pieces.some((p) => !p || p === ".." || p === ".") ||
            /^[a-z]:/i.test(path)
        )
            throw new FormatError("Invalid path in the task bundle.");
        if (pieces.some((p) => p.startsWith(".") || p === "__MACOSX")) return;
        const part = files.find((name) => path.endsWith("/" + name));
        if (!part) return;
        const folder = path.slice(0, -part.length - 1);
        const members = folders.get(folder) ?? new Map<string, Part>();
        if (members.has(part))
            throw new FormatError(
                "Duplicate task file. Select one copy per task.",
            );
        members.set(part, read);
        folders.set(folder, members);
    }
    async function parse() {
        const tasks: ErpTask[] = [];
        const selected = [...folders].filter(([path]) => {
            // The GitHub archive includes a parallel UI variant of every task.
            const sibling = path.replace(/(^|\/)tasks_ui\//, "$1tasks/");
            return path === sibling || !folders.has(sibling);
        });
        if (selected.length > 400)
            throw new FormatError("Choose up to 400 ERP-Bench tasks.");
        signal?.throwIfAborted();
        onProgress?.({ done: 0, total: selected.length });
        for (const [path, members] of selected) {
            signal?.throwIfAborted();
            const name = path.split("/").at(-1)!;
            const label = /^\d+_(easy|medium|hard)_/.test(name)
                ? "Task " + name.split("_")[0]
                : "Harbor task";
            async function text(index: number) {
                const part = members.get(files[index]);
                if (!part)
                    throw new FormatError(
                        label +
                            " needs " +
                            files[index] +
                            ". Select the complete ERP-Bench folder or ZIP.",
                    );
                signal?.throwIfAborted();
                const blob = await part();
                signal?.throwIfAborted();
                const size = blob instanceof Blob ? blob.size : blob.byteLength;
                total += size;
                if (!size || size > limits[index] || total > 48 * mib)
                    throw new FormatError(
                        label + " has empty or oversized task data.",
                    );
                return new TextDecoder("utf-8", { fatal: true }).decode(
                    blob instanceof Blob ? await blob.arrayBuffer() : blob,
                );
            }
            if (!members.has("task.toml"))
                throw new FormatError(
                    label +
                        " needs task.toml. Select the complete ERP-Bench folder or ZIP.",
                );
            try {
                tasks.push(
                    taskFromFiles(
                        name,
                        await text(1),
                        await text(2),
                        await text(3),
                    ),
                );
            } catch (e) {
                signal?.throwIfAborted();
                if (e instanceof FormatError) throw e;
                throw new FormatError(
                    label +
                        " has inconsistent instructions, scenario or reference plan. Choose an intact ERP-Bench download.",
                );
            }
            if (tasks.length % 5 === 0 || tasks.length === selected.length)
                onProgress?.({ done: tasks.length, total: selected.length });
        }
        signal?.throwIfAborted();
        if (!tasks.length)
            throw new FormatError(
                "No ERP-Bench tasks found. Select the folder containing task.toml, instruction.md, environment and solution.",
            );
        const result = await identifyTasks(tasks);
        signal?.throwIfAborted();
        return result;
    }
    if (Array.isArray(source)) {
        for (const file of source)
            collect(file.webkitRelativePath, async () => file);
        return parse();
    }
    if (!(source instanceof File)) {
        await walk(source, collect, signal);
        return parse();
    }
    if (source.size > 64 * mib)
        throw new FormatError(
            "Select an ERP-Bench ZIP up to 64 MiB or choose its folder.",
        );
    const { ZipReader, Uint8ArrayReader, Uint8ArrayWriter } =
        await import("@zip.js/zip.js/index-native.js");
    // Read the bounded archive once. Per-entry Blob reads can stall for
    // seconds in background tabs, even for a few hundred tiny files.
    signal?.throwIfAborted();
    const bytes = new Uint8Array(await source.arrayBuffer());
    signal?.throwIfAborted();
    const reader = new ZipReader(new Uint8ArrayReader(bytes), {
        useWebWorkers: false,
    });
    try {
        let entries = 0;
        for await (const entry of reader.getEntriesGenerator()) {
            signal?.throwIfAborted();
            if (++entries > maxEntries)
                throw new FormatError(
                    "Choose a smaller ZIP (up to 12,000 entries).",
                );
            if (entry.directory) continue;
            collect(entry.filename, async () => {
                // Never inflate scripts, environment images, or unrelated files.
                if (
                    entry.encrypted ||
                    entry.uncompressedSize > 160 * 1024 ||
                    entry.compressedSize > 256 * 1024
                )
                    throw new FormatError(
                        "Select an unencrypted ERP-Bench ZIP with tasks under 160 KiB per file.",
                    );
                return entry.getData(new Uint8ArrayWriter(), {
                    signal,
                    checkSignature: true,
                    checkOverlappingEntry: true,
                });
            });
        }
        return await parse();
    } catch (e) {
        signal?.throwIfAborted();
        if (e instanceof FormatError) throw e;
        throw new FormatError(
            "Cannot read this ZIP. Choose an intact ERP-Bench ZIP or select its extracted folder.",
        );
    } finally {
        await reader.close();
    }
}
