import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtemp, readdir, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { speechWeights } from "./speech-weights.mjs";

const bytes = Buffer.from("fixture");
const digest = createHash("sha256").update(bytes).digest("hex");

async function fixture(t) {
    const directory = await mkdtemp(join(tmpdir(), "studio-speech-"));
    t.after(() => rm(directory, { recursive: true, force: true }));
    const delays = [];
    const wait = async (delay) => delays.push(delay);
    return { directory, digest, wait, delays };
}

test("two maximum rate limits are respected and a second build needs no download", async (t) => {
    const setup = await fixture(t);
    let calls = 0;
    const download = async () =>
        ++calls <= 2
            ? new Response(null, {
                  status: 429,
                  headers: { "Retry-After": "90" },
              })
            : new Response(bytes);
    for (let i = 0; i < 2; i++)
        assert.deepEqual(await speechWeights({ ...setup, download }), bytes);
    assert.deepEqual(setup.delays, [90000, 90000]);
    assert.equal(calls, 3);
    assert.deepEqual(await readdir(setup.directory), [digest]);
});

test("no retries for permanent errors or waits outside the build limit", async (t) => {
    const setup = await fixture(t);
    for (const [status, retry] of [
        [403, "2"],
        [429, "121"],
    ]) {
        const download = async () =>
            new Response(null, { status, headers: { "Retry-After": retry } });
        await assert.rejects(
            speechWeights({ ...setup, download }),
            /failed with HTTP/,
        );
    }
    assert.deepEqual(setup.delays, []);
    assert.deepEqual(await readdir(setup.directory), []);
});

test("bad bytes never enter the cache and local files never use the network", async (t) => {
    const setup = await fixture(t);
    let calls = 0;
    const download = async () => {
        calls++;
        return new Response("bad");
    };
    await assert.rejects(speechWeights({ ...setup, download }), /checksum/);
    assert.deepEqual(await readdir(setup.directory), []);
    const path = join(setup.directory, digest);
    await assert.rejects(speechWeights({ ...setup, file: path, download }), {
        code: "ENOENT",
    });
    await writeFile(path, "bad");
    await assert.rejects(speechWeights({ ...setup, download }), /checksum/);
    await assert.rejects(
        speechWeights({ ...setup, file: path, download }),
        /checksum/,
    );
    assert.equal(calls, 1);
});

test("bounded retries after a transport failure and a temporary outage", async (t) => {
    const setup = await fixture(t);
    let calls = 0;
    const download = async () => {
        if (++calls === 1) throw new Error("timeout");
        return new Response(null, { status: 503 });
    };
    await assert.rejects(speechWeights({ ...setup, download }), /503/);
    assert.deepEqual(setup.delays, [5000, 10000]);
    assert.equal(calls, 3);
});
