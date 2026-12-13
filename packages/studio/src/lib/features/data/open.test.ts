import { afterEach, describe, expect, it, vi } from "vitest";
import { createHarness } from "#lib/test/studio-harness.ts";
import { artifactTitle, openArtifact } from "./open.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

describe("openArtifact", () => {
    it("opens a dataset with its kind in the key and params", () => {
        const { studio } = createHarness();
        openArtifact(studio, { kind: "datasets", id: "d1", name: "support" });
        expect(studio.detail).toEqual({
            key: "artifact:datasets:d1",
            title: "support",
            label: "Dataset",
            view: "artifact",
            params: { kind: "datasets", id: "d1" },
        });
    });

    it("labels other kinds as source snapshots and falls back without a name", () => {
        const { studio } = createHarness();
        openArtifact(studio, { kind: "snapshots", id: "s1" });
        expect(studio.detail).toMatchObject({
            key: "artifact:snapshots:s1",
            title: "Artifact",
            label: "Source snapshot",
        });
    });

    it("titles a loaded artifact by its source or spec name", () => {
        expect(artifactTitle({ source: { name: "crm" } })).toBe("crm");
        expect(artifactTitle({ spec: { name: "support" } })).toBe("support");
        expect(artifactTitle({})).toBe("Artifact");
    });
});
