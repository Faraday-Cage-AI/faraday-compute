import { createHash, randomUUID } from "node:crypto";
import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";

function retryDelay(response, attempt) {
    const retry = response?.headers.get("Retry-After")?.trim();
    const fallback = 2 ** attempt * 5000;
    if (!retry) return fallback;
    const delay = /^\d+$/.test(retry)
        ? Number(retry) * 1000
        : Date.parse(retry) - Date.now();
    return Number.isNaN(delay) ? fallback : Math.max(delay, fallback);
}

/** A cache hit, an explicit offline file and a download must all match the same pin. */
export async function speechWeights({
    directory,
    file,
    digest,
    download,
    wait = sleep,
}) {
    const cache = join(directory, digest);
    function verified(bytes) {
        if (createHash("sha256").update(bytes).digest("hex") !== digest)
            throw new Error("Whisper model checksum mismatch");
        return bytes;
    }
    if (file) return verified(await readFile(file));
    try {
        return verified(await readFile(cache));
    } catch (error) {
        if (error.code !== "ENOENT") throw error;
    }

    for (let attempt = 0; ; attempt++) {
        let response;
        let bytes;
        try {
            response = await download();
            if (!response.ok) {
                await response.body?.cancel();
                throw new Error(
                    "Whisper download failed with HTTP " + response.status,
                );
            }
            bytes = Buffer.from(await response.arrayBuffer());
        } catch (error) {
            const status = response?.status;
            const transient =
                !status ||
                response.ok ||
                status === 408 ||
                status === 429 ||
                status >= 500;
            const delay = retryDelay(response, attempt);
            // Bound cold builds. Never shorten a longer server-requested wait.
            if (!transient || attempt >= 2 || delay > 90_000) throw error;
            await wait(delay);
            continue;
        }
        verified(bytes);
        await mkdir(directory, { recursive: true });
        const partial = cache + "." + randomUUID();
        try {
            await writeFile(partial, bytes, { flag: "wx" });
            await rename(partial, cache);
        } finally {
            await rm(partial, { force: true });
        }
        return bytes;
    }
}
