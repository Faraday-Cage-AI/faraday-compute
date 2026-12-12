import { afterEach, describe, expect, it, vi } from "vitest";
import { createHarness } from "#lib/test/studio-harness.ts";
import {
    openLearningDraft,
    openManagedRun,
    openManagedRunForm,
    openNewLearningDraft,
    openTrainingRecord,
} from "./open.ts";
import { managedRun, runId } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

describe("training openers", () => {
    it("opens a managed run with its name, base model and method", () => {
        const { studio } = createHarness();
        openManagedRun(studio, managedRun());
        expect(studio.detail).toEqual({
            key: `managed-run:${runId}`,
            title: "first-run",
            label: "tiny · SFT · examples",
            view: "managed-run",
            params: { id: runId },
        });
    });

    it("labels an inference session and falls back without the run's name", () => {
        const { studio } = createHarness();
        openManagedRun(studio, {
            ...managedRun(),
            serving_from: "b".repeat(32),
        });
        expect(studio.detail?.label).toBe("tiny · Inference session");
        openManagedRun(studio, { id: runId });
        expect(studio.detail).toMatchObject({
            key: `managed-run:${runId}`,
            title: "Training run",
            label: "Training run",
        });
        openManagedRun(studio, { id: runId, serving_from: "b".repeat(32) });
        expect(studio.detail).toMatchObject({
            title: "Inference session",
            label: "Inference session",
        });
    });

    it("opens a learning draft, titled Learning draft until its name is known", () => {
        const { studio } = createHarness();
        openLearningDraft(studio, { id: "draft-1" });
        expect(studio.detail).toEqual({
            key: "learning-draft:draft-1",
            title: "Learning draft",
            label: "Learning draft",
            view: "learning-draft",
            params: { id: "draft-1" },
        });
        openLearningDraft(studio, { id: "draft-1", name: "support-v1" });
        expect(studio.detail?.title).toBe("support-v1");
    });

    it("opens a recorded cloud run", () => {
        const { studio } = createHarness();
        openTrainingRecord(studio, {
            id: "record-1",
            name: "import-a",
            model: "tiny",
        });
        expect(studio.detail).toEqual({
            key: "training-record:record-1",
            title: "import-a",
            label: "tiny · Recorded cloud run",
            view: "training-record",
            params: { id: "record-1" },
        });
        openTrainingRecord(studio, { id: "record-2" });
        expect(studio.detail).toMatchObject({
            title: "Recorded cloud run",
            label: "Recorded cloud run",
        });
    });

    it("leaves the run and draft forms to the Training page", () => {
        const { studio } = createHarness();
        expect(() => openManagedRunForm(studio)).toThrow(
            "The training run form lands with the Training page.",
        );
        expect(() => openNewLearningDraft(studio, { method: "dpo" })).toThrow(
            "The learning draft form lands with the Training page.",
        );
        expect(studio.form).toBeNull();
    });
});
