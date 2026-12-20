// Pin the English speech weights just like the npm readers. Files are served by
// Studio itself. Opening Studio does not download any of these in the browser.
import { speechWeights } from "./speech-weights.mjs";
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const studio = join(import.meta.dirname, "..");
const dest = join(studio, "static/media/v1");
const runtime = "@fugood/node-whisper-wasm";
const digest =
    "c77c5766f1cef09b6b7d47f21b546cbddd4157886b3b5d6d4f709e91e66c7c2b";
const model =
    "https://huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/ggml-tiny.en-q5_1.bin";

await mkdir(join(dest, "wasm"), { recursive: true });
for (const [asset, name] of [
    ["tesseract.js/dist/worker.min.js", "ocr-worker.js"],
    [
        "tesseract.js-core/tesseract-core-lstm.wasm.js",
        "tesseract-core-lstm.wasm.js",
    ],
    [
        "@tesseract.js-data/eng/4.0.0_best_int/eng.traineddata.gz",
        "eng.traineddata.gz",
    ],
    [runtime + "/index.js", "index.js"],
    [runtime + "/wasm/whisper-node.js", "wasm/whisper-node.js"],
    ["pdfjs-dist/build/pdf.worker.min.mjs", "pdf.worker.mjs"],
])
    await copyFile(join(studio, "node_modules", asset), join(dest, name));
await copyFile(
    join(import.meta.dirname, "speech-worker.js"),
    join(dest, "speech-worker.js"),
);
const wasm = await readFile(
    join(studio, "node_modules", runtime, "wasm/whisper-node.wasm"),
);
await writeFile(join(dest, "runtime.bin"), gzipSync(wasm));
// Keep individual files small enough for a base64-encoded Lambda response.
const bytes = await speechWeights({
    directory: join(studio, "node_modules/.cache/faraday-whisper"),
    file: process.env.FARADAY_WHISPER_MODEL,
    digest,
    download: () => fetch(model, { signal: AbortSignal.timeout(90000) }),
});
const slice = 3 * 1024 * 1024;
const parts = [];
for (let pos = 0; pos < bytes.length; pos += slice) {
    const part = "speech-" + parts.length + ".bin";
    await writeFile(join(dest, part), bytes.subarray(pos, pos + slice));
    parts.push(part);
}
await writeFile(join(dest, "model.json"), JSON.stringify({ digest, parts }));
