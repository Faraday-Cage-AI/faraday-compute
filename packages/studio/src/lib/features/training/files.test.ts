import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
} from "#lib/test/studio-harness.ts";
import {
    downloadManagedFile,
    downloadManagedManifest,
    loadManagedFiles,
    managedFilePath,
    managedDownloadLimit,
} from "./files.ts";
import { weightCommand } from "./weight-download.ts";
import { blobResponse, runId } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

async function sha256(blob: Blob): Promise<string> {
    const digest = await crypto.subtle.digest(
        "SHA-256",
        await blob.arrayBuffer(),
    );
    return Buffer.from(digest).toString("hex");
}

describe("managed model files", () => {
    it("test_download_verifies_bytes_and_digest_and_rejects_unlisted_files", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const data = new Blob(["real weights"]);
        const sha = await sha256(data);
        const manifest = {
            model: {
                files: {
                    "model.safetensors": { bytes: data.size, sha256: sha },
                },
            },
            adapter: { files: {} },
        };
        let weights = data;
        h.route = async (path) =>
            path.endsWith("/artifact")
                ? response(200, manifest)
                : blobResponse(weights);
        const files = await loadManagedFiles(studio, runId);
        expect(h.calls[0].path).toBe(`/v1/managed-runs/${runId}/artifact`);
        const [file] = files.groups[0].files;
        expect(file).toEqual({
            group: "merged",
            name: "model.safetensors",
            path: "merged/model.safetensors",
            sha256: sha,
            bytes: data.size,
        });
        const fileReads = () =>
            h.calls.filter((call) => call.path.includes("/files/"));

        await downloadManagedFile(studio, runId, file);
        expect(h.downloads).toHaveLength(1);
        expect(h.downloads[0].filename).toBe("model.safetensors");
        expect(fileReads()[0].path).toMatch(
            /\/files\/merged\/model.safetensors$/,
        );
        weights = new Blob(["fake weights"]);
        await expect(downloadManagedFile(studio, runId, file)).rejects.toThrow(
            /verification/,
        );
        expect(h.downloads).toHaveLength(1);
        await expect(
            downloadManagedFile(studio, runId, {
                path: "merged/../../private",
            }),
        ).rejects.toThrow(/manifest/);
        expect(fileReads()).toHaveLength(2);

        const reply = deferred<Response>();
        h.route = () => reply.wait();
        const pending = downloadManagedFile(studio, runId, file);
        studio.nextViewGeneration();
        reply.resolve(blobResponse(data));
        await pending;
        expect(h.downloads).toHaveLength(1);

        const later = deferred<Response>();
        h.route = () => later.wait();
        const reconnected = downloadManagedFile(studio, runId, file);
        studio.epoch++;
        later.resolve(blobResponse(data));
        // The shared request layer rejects a reply from an earlier connection.
        await expect(reconnected).rejects.toThrow(/connection changed/);
        expect(h.downloads).toHaveLength(1);
    });

    it("lists merged and adapter files and gives large files a command instead", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        const sha = "d".repeat(64);
        h.route = async () =>
            response(200, {
                model: {
                    files: {
                        "model-00001.safetensors": {
                            bytes: managedDownloadLimit + 1,
                            sha256: sha,
                        },
                    },
                },
                adapter: {
                    files: {
                        "adapter_config.json": { bytes: 10, sha256: sha },
                    },
                },
            });
        const { groups } = await loadManagedFiles(studio, runId);
        expect(
            groups.map((g) => [g.label, g.files.map((f) => f.path)]),
        ).toEqual([
            ["Merged model", ["merged/model-00001.safetensors"]],
            ["LoRA adapter", ["adapter/adapter_config.json"]],
        ]);
        const large = groups[0].files[0];
        const space = "ws-d0c0d0c0d0c0d0c0";
        const source = { ...large, path: managedFilePath(runId, large) };
        expect(weightCommand(source, space)).toContain(
            "$url/w/" +
                space +
                "/v1/managed-runs/" +
                runId +
                "/files/merged/model-00001.safetensors",
        );
        expect(() => weightCommand(source, "../bad")).toThrow();
        const command = weightCommand(source, "home");
        expect(command).toContain(
            "$url/v1/managed-runs/" +
                runId +
                "/files/merged/model-00001.safetensors",
        );
        expect(command).toContain("out='./model-00001.safetensors'");
        expect(command).toContain(sha);
        const reads = h.calls.length;
        await expect(downloadManagedFile(studio, runId, large)).rejects.toThrow(
            /download command/,
        );
        expect(h.calls).toHaveLength(reads);
    });

    it("rejects a malformed manifest and forgets manifests on disconnect", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        h.route = async () =>
            response(200, { model: { files: { x: { bytes: 1 } } } });
        await expect(loadManagedFiles(studio, runId)).rejects.toThrow(
            "Model files could not be verified. Reopen the run.",
        );
        const sha = "e".repeat(64);
        h.route = async () =>
            response(200, {
                model: { files: { x: { bytes: 1, sha256: sha } } },
                adapter: { files: {} },
            });
        const { groups } = await loadManagedFiles(studio, runId);
        studio.disconnect(false);
        connectHarness(h);
        await expect(
            downloadManagedFile(studio, runId, groups[0].files[0]),
        ).rejects.toThrow(/manifest/);
    });

    it("saves the current manifest for the open view only", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        h.route = async () => response(200, { model: { files: {} } });
        await downloadManagedManifest(studio, runId);
        expect(h.downloads.map((d) => d.filename)).toEqual([
            `${runId}-manifest.json`,
        ]);
        const reply = deferred<Response>();
        h.route = () => reply.wait();
        const pending = downloadManagedManifest(studio, runId);
        studio.closeDetail();
        reply.resolve(response(200, {}));
        await pending;
        expect(h.downloads).toHaveLength(1);
    });
});
