// Parsers only receive local bytes. No object URL or file name is sent to an API.
const readers = "/studio/media/v1/";
const maxPixels = 24_000_000;
const maxText = 64_000;
const rate = 16_000;
const seconds = 360;
class MediaProblem extends Error {}

function checkText(text: string) {
    text = text.trim();
    if (!text || text.includes("\0"))
        throw new MediaProblem(
            "No readable text. Enter the text manually or try another file.",
        );
    if (text.length > maxText)
        throw new MediaProblem(
            "Split this into smaller files under 64,000 characters.",
        );
    return text;
}

async function ocr(image: HTMLCanvasElement, signal: AbortSignal) {
    signal.throwIfAborted();
    // Hold the Worker directly, including during initialization. Tesseract.js
    // 7's createWorker promise only exposes terminate after the model loads.
    const worker = new Worker(readers + "ocr-worker.js");
    const stopped = AbortSignal.any([signal, AbortSignal.timeout(60000)]);
    const terminate = () => worker.terminate();
    stopped.addEventListener("abort", terminate, { once: true });
    function run(action: string, payload: object): Promise<{ text: string }> {
        stopped.throwIfAborted();
        return new Promise((resolve, reject) => {
            const fail = () =>
                reject(
                    new MediaProblem(
                        "Image reader stopped. Retry or enter the text manually.",
                    ),
                );
            stopped.addEventListener("abort", fail, { once: true });
            worker.onerror = worker.onmessageerror = fail;
            worker.onmessage = ({ data }) => {
                if (data.action !== action || data.status === "progress")
                    return;
                stopped.removeEventListener("abort", fail);
                if (data.status === "resolve") resolve(data.data);
                else fail();
            };
            worker.postMessage({
                workerId: "reader",
                jobId: action,
                action,
                payload,
            });
        });
    }
    try {
        const bytes = await new Promise<Blob>((resolve, reject) =>
            image.toBlob((blob) => (blob ? resolve(blob) : reject())),
        );
        await run("load", {
            options: {
                lstmOnly: true,
                corePath: readers + "tesseract-core-lstm.wasm.js",
            },
        });
        await run("loadLanguage", {
            langs: ["eng"],
            options: {
                langPath: readers.slice(0, -1),
                lstmOnly: true,
                cacheMethod: "none",
                gzip: true,
            },
        });
        await run("initialize", { langs: "eng", oem: 1, config: {} });
        const { text } = await run("recognize", {
            image: new Uint8Array(await bytes.arrayBuffer()),
            options: {},
            output: { text: true },
        });
        return text;
    } finally {
        stopped.removeEventListener("abort", terminate);
        terminate();
    }
}

function surface(width: number, height: number) {
    if (width * height > maxPixels || !(width > 0 && height > 0))
        throw new MediaProblem("Use an image or page up to 24 megapixels.");
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context)
        throw new MediaProblem("Image reading is unavailable in this browser.");
    context.fillStyle = "#fff";
    context.fillRect(0, 0, width, height);
    return context;
}

async function imageText(file: File, signal: AbortSignal) {
    const image = await createImageBitmap(file);
    try {
        signal.throwIfAborted();
        const context = surface(image.width, image.height);
        context.drawImage(image, 0, 0);
        return await ocr(context.canvas, signal);
    } finally {
        image.close();
    }
}

async function pdfText(bytes: ArrayBuffer, signal: AbortSignal) {
    const pdf = await import("pdfjs-dist");
    signal.throwIfAborted();
    pdf.GlobalWorkerOptions.workerSrc = readers + "pdf.worker.mjs";
    const task = pdf.getDocument({
        data: new Uint8Array(bytes),
        isEvalSupported: false,
        useWasm: false,
        maxImageSize: maxPixels,
        disableFontFace: true,
    });
    const stop = () => {
        void task.destroy().catch(() => {});
    };
    signal.addEventListener("abort", stop, { once: true });
    try {
        const doc = await task.promise;
        if (doc.numPages > 24)
            throw new MediaProblem(
                "Split this PDF into files of up to 24 pages.",
            );
        const pages: string[] = [];
        for (let i = 1; i <= doc.numPages; i++) {
            signal.throwIfAborted();
            const page = await doc.getPage(i);
            const { items } = await page.getTextContent();
            let text = items
                .map((item) =>
                    "str" in item ? item.str + (item.hasEOL ? "\n" : " ") : "",
                )
                .join("")
                .trim();
            // A scan may have a digital page number or header. Check for
            // painted images even when the page has a native text layer.
            const { fnArray } = await page.getOperatorList();
            const images = [
                pdf.OPS.paintImageXObject,
                pdf.OPS.paintInlineImageXObject,
                pdf.OPS.paintImageXObjectRepeat,
                pdf.OPS.paintInlineImageXObjectGroup,
            ];
            if (!text || fnArray.some((op) => images.includes(op))) {
                const viewport = page.getViewport({ scale: 1.75 });
                const ctx = surface(
                    Math.ceil(viewport.width),
                    Math.ceil(viewport.height),
                );
                await page.render({ canvas: ctx.canvas, viewport }).promise;
                const scanned = await ocr(ctx.canvas, signal);
                const normalize = (line: string) =>
                    line.trim().toLowerCase().replace(/\s+/g, " ");
                const existing = normalize(text);
                const extra = scanned
                    .split(/\r?\n/)
                    .filter((line) => !existing.includes(normalize(line)));
                text = [text, ...extra].join("\n").trim();
            }
            if (!text.trim())
                throw new MediaProblem(
                    "Page " +
                        i +
                        " has no readable text. Check the PDF or extract individual pages.",
                );
            pages.push(text.trim());
            checkText(pages.join("\n\n"));
            page.cleanup();
        }
        return pages.join("\n\n");
    } finally {
        signal.removeEventListener("abort", stop);
        await task.destroy();
    }
}

const tooLong = "Use audio up to 6 minutes per file.";
const audioProblem =
    "Could not read this audio track. Try exporting a WAV file.";
// macOS voice exports are often uncompressed AIFC, unsupported by some browsers.
export function aiffSamples(bytes: ArrayBuffer) {
    const view = new DataView(bytes);
    const tag = (at: number) =>
        String.fromCharCode(...new Uint8Array(bytes, at, 4));
    if (tag(0) !== "FORM" || !["AIFF", "AIFC"].includes(tag(8)))
        throw new MediaProblem(audioProblem);
    let channels = 0,
        frames = 0,
        frequency = 0,
        start = 0,
        end = 0;
    for (let pos = 12; pos + 8 <= bytes.byteLength;) {
        const size = view.getUint32(pos + 4),
            at = pos + 8;
        if (at + size > bytes.byteLength) throw new MediaProblem(audioProblem);
        if (tag(pos) === "COMM") {
            if (
                size < 18 ||
                view.getUint16(at + 6) !== 16 ||
                (tag(8) === "AIFC" &&
                    (size < 22 || !["twos", "NONE"].includes(tag(at + 18))))
            )
                throw new MediaProblem(audioProblem);
            channels = view.getUint16(at);
            frames = view.getUint32(at + 2);
            frequency =
                Number(view.getBigUint64(at + 10)) *
                2 ** (view.getUint16(at + 8) - 16383 - 63);
        }
        if (tag(pos) === "SSND" && size >= 8) {
            start = at + 8 + view.getUint32(at);
            end = at + size;
        }
        pos = at + size + (size % 2);
    }
    if (
        !start ||
        channels < 1 ||
        channels > 8 ||
        !frames ||
        !(frequency >= 8000 && frequency <= 192000) ||
        start + frames * channels * 2 > end
    )
        throw new MediaProblem(audioProblem);
    if (frames / frequency > seconds) throw new MediaProblem(tooLong);
    const pcm = new Float32Array(Math.floor((frames * rate) / frequency));
    for (let i = 0; i < pcm.length; i++) {
        const offset =
            start + Math.floor((i * frequency) / rate) * channels * 2;
        for (let j = 0; j < channels; j++)
            pcm[i] += view.getInt16(offset + 2 * j) / (32768 * channels);
    }
    return pcm;
}

async function samples(bytes: ArrayBuffer, ext: string) {
    if (ext === "aiff") return aiffSamples(bytes);
    const audio = await new OfflineAudioContext(1, 1, rate).decodeAudioData(
        bytes,
    );
    if (audio.duration > seconds) throw new MediaProblem(tooLong);
    const pcm = new Float32Array(audio.length);
    for (let c = 0; c < audio.numberOfChannels; c++) {
        const data = audio.getChannelData(c);
        for (let i = 0; i < pcm.length; i++)
            pcm[i] += data[i] / audio.numberOfChannels;
    }
    return pcm;
}

// The picker processes one file at a time. Share one speech reader only within
// this import. Cancel and idle cleanup both release the model and samples.
const readersByImport = new WeakMap<AbortSignal, Worker>();
const idle = new WeakMap<Worker, number>();
function transcribe(pcm: Float32Array, signal: AbortSignal) {
    signal.throwIfAborted();
    if (!pcm.some((x) => Math.abs(x) > 0.001))
        throw new MediaProblem("No speech detected. Check the recording.");
    const worker =
        readersByImport.get(signal) ??
        new Worker(readers + "speech-worker.js", { type: "module" });
    readersByImport.set(signal, worker);
    window.clearTimeout(idle.get(worker));
    function release() {
        worker.terminate();
        readersByImport.delete(signal);
    }
    return new Promise<string>((resolve, reject) => {
        function finish(text?: string) {
            signal.removeEventListener("abort", fail);
            window.clearTimeout(timeout);
            worker.onmessage = worker.onerror = null;
            if (!text) {
                release();
                reject(
                    new MediaProblem(
                        "Speech reader unavailable or no speech detected. Retry or enter a transcript.",
                    ),
                );
            } else {
                idle.set(worker, window.setTimeout(release, 20000));
                resolve(text);
            }
        }
        const fail = () => finish();
        signal.addEventListener("abort", fail, { once: true });
        const timeout = window.setTimeout(fail, 180000);
        worker.onerror = fail;
        worker.onmessage = (event) => finish(event.data?.text);
        worker.postMessage(pcm, [pcm.buffer]);
    });
}

export async function extractMedia(
    file: File,
    signal: AbortSignal,
): Promise<string> {
    signal.throwIfAborted();
    if (!file.size || file.size > 32 * 1024 * 1024)
        throw new MediaProblem("Choose a nonempty file up to 32 MiB.");
    const ext = file.name.split(".").pop()?.toLowerCase() ?? "";
    let message =
        "Could not read this file. Check its format or enter the text manually.";
    try {
        let text: string;
        if (["jpg", "jpeg", "webp", "png"].includes(ext))
            text = await imageText(file, signal);
        else {
            const bytes = await file.arrayBuffer();
            signal.throwIfAborted();
            if (ext === "pdf") {
                message =
                    "Could not read this PDF. Check for a password or export individual pages.";
                text = await pdfText(bytes, signal);
            } else if (ext === "txt")
                text = new TextDecoder("utf-8", { fatal: true }).decode(bytes);
            else if (
                ["wav", "mp3", "m4a", "mp4", "webm", "ogg", "aiff"].includes(
                    ext,
                )
            ) {
                message = audioProblem;
                text = await transcribe(await samples(bytes, ext), signal);
            } else throw new MediaProblem("Unsupported file type.");
        }
        signal.throwIfAborted();
        return checkText(text);
    } catch (error) {
        signal.throwIfAborted();
        if (error instanceof MediaProblem) throw error;
        throw new MediaProblem(message);
    }
}
