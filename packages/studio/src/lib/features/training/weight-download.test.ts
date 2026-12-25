import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";
import { expect, it, vi } from "vitest";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { saveWeight, weightCommand } from "./weight-download.ts";

const workspace = "ws-c0dec0dec0dec0de";
const prefix = "/v1/managed-runs/" + "a".repeat(32) + "/files/merged/";
const file = (name: string, data: string) => ({
    path: prefix + name,
    bytes: Buffer.byteLength(data),
    sha256: createHash("sha256").update(data).digest("hex"),
});

it.each([
    "../file",
    "%2e%2e/file",
    "//shard",
    "bad'file",
    "$run",
    "two\nfiles",
    "-file;",
    "f?secret",
    "file\\path",
])("rejects an unsupported command path %j", (name) => {
    expect(() => weightCommand(file(name, "bytes"), workspace)).toThrow();
});

it("keeps the real shard names and publishes only new verified files", async () => {
    const dir = await mkdtemp(join(tmpdir(), "studio-shards-"));
    const requests: string[] = [];
    const first = "model-00001.safetensors";
    const second = "model-00002.safetensors";
    let body = "first";
    const server = createServer((req, res) => {
        requests.push(req.url!);
        if (req.headers.authorization !== "Bearer local-fixture")
            return res.writeHead(401).end();
        if (body === "interrupted") {
            res.setHeader("Content-Length", 5);
            res.setHeader("Connection", "close");
        }
        res.end(body === "interrupted" ? "x" : body);
    });
    try {
        await new Promise<void>((resolve) =>
            server.listen(0, "127.0.0.1", resolve),
        );
        const address = server.address();
        if (!address || typeof address === "string") throw new Error();
        const run = (name: string, expected: string) =>
            promisify(execFile)(
                "/bin/sh",
                [
                    "-c",
                    weightCommand(file("weights/" + name, expected), workspace),
                ],
                {
                    cwd: dir,
                    timeout: 5000,
                    env: {
                        PATH: process.env.PATH,
                        FARADAY_URL: "http://127.0.0.1:" + address.port + "/",
                        FARADAY_API_TOKEN: "local-fixture",
                    },
                },
            );
        await run(first, body);
        await writeFile(join(dir, "model-file"), "untouched");
        body = "other";
        await expect(run(first, body)).rejects.toThrow();
        expect(requests).toEqual([
            "/w/" + workspace + prefix + "weights/" + first,
        ]);
        for (body of ["wrong", "too many", "x", "interrupted"]) {
            await expect(run(second, "other")).rejects.toThrow();
            expect((await readdir(dir)).sort()).toEqual([first, "model-file"]);
        }
        body = "other";
        await run(second, body);
        expect(await readFile(join(dir, first), "utf8")).toBe("first");
        expect(await readFile(join(dir, second), "utf8")).toBe("other");
        expect(await readFile(join(dir, "model-file"), "utf8")).toBe(
            "untouched",
        );
        expect((await readdir(dir)).sort()).toEqual([
            first,
            second,
            "model-file",
        ]);
    } finally {
        server.closeAllConnections();
        server.close();
        await rm(dir, { recursive: true, force: true });
    }
}, 15000);

it.each([
    "workspace",
    "view",
    "connection",
    "manifest",
    "extra bytes",
    "short body",
    "disk full",
])(
    "discards the staged copy when a transfer fails or changes (%s)",
    async (change) => {
        const h = connectHarness(createHarness());
        let reviewed = true;
        const abort = vi.fn(async () => {});
        const close = vi.fn(async () => {});
        const write = vi.fn(async () => {
            if (change === "workspace") h.studio.workspaceId = workspace;
            if (change === "connection") h.studio.epoch++;
            if (change === "view") h.studio.nextViewGeneration();
            if (change === "manifest") reviewed = false;
            if (change === "disk full") throw new Error("disk full");
        });
        const target = {
            getFile: async () => ({ size: 0 }),
            createWritable: async () => ({ write, abort, close }),
        } as unknown as FileSystemFileHandle;
        h.route = async () =>
            new Response(
                change === "extra bytes"
                    ? "abcde"
                    : change === "short body"
                      ? "abc"
                      : "abcd",
            );
        await expect(
            saveWeight(
                h.studio,
                file("shard", "abcd"),
                async () => target,
                new AbortController().signal,
                () => reviewed,
                () => {},
            ),
        ).rejects.toThrow();
        expect(abort).toHaveBeenCalledOnce();
        expect(close).not.toHaveBeenCalled();
        expect(write).toHaveBeenCalledTimes(change === "extra bytes" ? 0 : 1);
    },
);
