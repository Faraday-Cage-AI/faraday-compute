import { afterEach, describe, expect, it, vi } from "vitest";
import { createHarness, response } from "#lib/test/studio-harness.ts";
import { readManagedState } from "./managed.ts";
import { readTrainingRecords } from "./records.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

describe("training reads", () => {
    it("keeps the saved records with a notice when recorded training cannot be read", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        h.route = async () =>
            response(200, {
                items: [{ id: "r" }],
                errors: [],
                next_cursor: null,
            });
        const loaded = await readTrainingRecords(studio);
        expect(loaded).toEqual({
            items: [{ id: "r" }],
            errors: [],
            next_cursor: null,
            error: "",
        });
        studio.trainingRecords = loaded;
        for (const failing of [
            async () => response(500, {}),
            async () => response(200, { items: [] }),
        ]) {
            h.route = failing;
            expect(await readTrainingRecords(studio)).toEqual({
                ...loaded,
                error: "Recorded training could not be refreshed. Showing the last saved state.",
            });
        }
    });

    it("requires a model catalog and a run list", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        h.route = async (path) =>
            response(
                200,
                path === "/v1/managed-runs/catalog"
                    ? { models: [], available: true }
                    : { items: [{ id: "a" }] },
            );
        const state = await readManagedState(studio);
        expect(state).toMatchObject({
            catalog: { models: [], available: true },
            items: [{ id: "a" }],
            error: "",
        });
        h.route = async () => response(200, []);
        await expect(readManagedState(studio)).rejects.toThrow(
            "Training runs could not be loaded.",
        );
    });
});
