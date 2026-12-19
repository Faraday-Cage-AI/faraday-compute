// Dedicated, same-origin worker. Only static runtime assets are fetched.
// PCM, transcript and decoder state live for the current import only.
import { configureWasm, initWhisper } from "./index.js";

async function asset(name) {
    // eslint-disable-next-line no-restricted-globals -- fixed, same-origin static assets in a dedicated worker
    const response = await fetch(new URL(name, self.location.href), {
        redirect: "error",
    });
    if (!response.ok) throw new Error("Speech reader unavailable");
    return response;
}

async function load() {
    const { digest, parts } = await (await asset("model.json")).json();
    const buffers = [];
    for (const [index, part] of parts.entries()) {
        if (part !== "speech-" + index + ".bin" || index >= 16)
            throw new Error("Invalid speech asset");
        buffers.push(await (await asset(part)).arrayBuffer());
    }
    const model = new Blob(buffers);
    const hash = new Uint8Array(
        await crypto.subtle.digest("SHA-256", await model.arrayBuffer()),
    );
    if (
        Array.from(hash, (x) => x.toString(16).padStart(2, "0")).join("") !==
        digest
    )
        throw new Error("Damaged speech model");
    const compressed = (await asset("runtime.bin")).body;
    const wasmBinary = await new Response(
        compressed.pipeThrough(new DecompressionStream("gzip")),
    ).arrayBuffer();
    const wasmPath = URL.createObjectURL(
        new Blob([wasmBinary], { type: "application/wasm" }),
    );
    configureWasm({
        worker: false,
        threads: false,
        wasmPath,
    });
    const url = URL.createObjectURL(model);
    try {
        return await initWhisper({
            filePath: url,
            useGpu: false,
            cacheModel: false,
        });
    } finally {
        URL.revokeObjectURL(wasmPath);
        URL.revokeObjectURL(url);
    }
}

let context;
self.onmessage = async ({ data }) => {
    try {
        context ??= await load();
        const { promise } = context.transcribeData(data, {
            language: "en",
            maxThreads: 1,
        });
        const { result } = await promise;
        self.postMessage({ text: result });
    } catch {
        self.postMessage({ failed: true });
    }
};
