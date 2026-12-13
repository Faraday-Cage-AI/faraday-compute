import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
} from "#lib/test/studio-harness.ts";
import { readManagedState } from "./managed.ts";
import {
    belowBaseModel,
    hostingOutcome,
    newTrainingRecords,
    readTrainingRecords,
    recordSeconds,
    refreshTrainingRecords,
    trainingRecordFilterText,
} from "./records.ts";
import { recordedRun } from "./testing/draft-fixtures.ts";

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

    it("test_history_failure_keeps_last_record_and_late_read_cannot_cross_session", async () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        studio.trainingRecords.items = [{ id: "saved" }];
        h.route = async () => {
            throw new Error("private service error");
        };
        const failed = await readTrainingRecords(studio);
        expect(failed.items).toEqual([{ id: "saved" }]);
        expect(failed.error).toMatch(/could not be refreshed/);
        expect(failed.error).not.toContain("private");

        const gate = deferred<Response>();
        h.route = () => gate.wait();
        const read = refreshTrainingRecords(studio);
        studio.epoch++;
        studio.trainingRecords = newTrainingRecords();
        gate.resolve(
            response(200, {
                items: [{ id: "obsolete" }],
                errors: [],
                next_cursor: null,
            }),
        );
        expect(await read).toBe(false);
        expect(studio.trainingRecords.items).toEqual([]);

        h.route = async () =>
            response(200, {
                items: [{ id: "new" }],
                errors: [],
                next_cursor: null,
            });
        expect(await refreshTrainingRecords(studio)).toBe(true);
        expect(studio.trainingRecords.items).toEqual([{ id: "new" }]);
        expect(h.calls.every((c) => c.options.method === undefined)).toBe(true);
    });

    it("describes a receipt's search text, quality, hosting and durations", () => {
        const r = recordedRun();
        expect(trainingRecordFilterText(r)).toBe(
            "synthetic-pilot synthetic/model synthetic-job",
        );
        expect(belowBaseModel(r.spec)).toBe(true);
        expect(
            belowBaseModel({
                ...r.spec,
                evaluation: { ...r.spec.evaluation, trained_passed: 11 },
            }),
        ).toBe(false);
        expect(hostingOutcome("capacity_unavailable")).toBe(
            "Cloud capacity unavailable",
        );
        expect(hostingOutcome("toString")).toBe("Not verified");
        expect(recordSeconds(1101.54)).toMatch(/^1.?101\.5 s$/);
    });
});
