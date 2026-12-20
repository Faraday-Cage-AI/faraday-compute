import { readErpDataset, type ImportProgress } from "./erp-files.ts";
import type { ErpDataset } from "./erp-bench.ts";

export type ImportMessage =
    { progress: ImportProgress } | { result: ErpDataset } | { error: string };

function reply(message: ImportMessage) {
    self.postMessage(message);
}

self.onmessage = async ({ data }: MessageEvent<File>) => {
    try {
        const result = await readErpDataset(data, {
            onProgress: (progress) => reply({ progress }),
        });
        reply({ result });
    } catch (error) {
        reply({
            error:
                error instanceof Error
                    ? error.message
                    : "Cannot read this ZIP.",
        });
    }
};
