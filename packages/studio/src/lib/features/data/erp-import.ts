import type { ErpDataset } from "./erp-bench.ts";
import {
    readErpDataset,
    type ImportOptions,
    type UploadSource,
} from "./erp-files.ts";
import type { ImportMessage } from "./erp-worker.ts";

export async function importErpDataset(
    source: UploadSource,
    options: ImportOptions,
): Promise<ErpDataset> {
    // Directory entries are local handles and cannot be cloned to a worker.
    if (!(source instanceof File) || typeof Worker === "undefined")
        return readErpDataset(source, options);
    const { signal, onProgress } = options;
    signal?.throwIfAborted();
    const worker = new Worker(new URL("./erp-worker.ts", import.meta.url), {
        type: "module",
    });
    let cancel: (() => void) | undefined;
    try {
        return await new Promise<ErpDataset>((resolve, reject) => {
            cancel = () => reject(signal?.reason);
            signal?.addEventListener("abort", cancel, { once: true });
            worker.onmessage = ({ data }: MessageEvent<ImportMessage>) => {
                if (signal?.aborted) return;
                if ("progress" in data) onProgress?.(data.progress);
                else if ("result" in data) resolve(data.result);
                else reject(new Error(data.error));
            };
            worker.onerror = worker.onmessageerror = () =>
                reject(
                    new Error(
                        "Cannot open this ZIP in the browser. Reload Studio or choose the extracted folder.",
                    ),
                );
            worker.postMessage(source);
        });
    } finally {
        if (cancel) signal?.removeEventListener("abort", cancel);
        worker.terminate();
    }
}
