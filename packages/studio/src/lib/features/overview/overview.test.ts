import { describe, expect, it } from "vitest";
import { freshRecords } from "#lib/state/records.ts";
import {
    enabledEndpoints,
    overviewStats,
    pendingReviews,
    trainingPanelTitle,
    trainingReadiness,
} from "./overview.ts";

const empty = () => ({
    ...freshRecords(),
    workspace: { tenant: "synthetic", errors: [], artifacts: [] },
});

describe("overviewStats", () => {
    it("shows a dash for every figure until a workspace loads", () => {
        const stats = overviewStats(freshRecords());
        expect(stats.map((s) => s.value)).toEqual(["—", "—", "—", "—"]);
        expect(stats.map((s) => s.label)).toEqual([
            "Datasets",
            "Training runs",
            "Evaluations",
            "Inference",
        ]);
    });

    it("counts an empty workspace as zeros", () => {
        const stats = overviewStats(empty());
        expect(stats.map((s) => [s.value, s.note])).toEqual([
            ["0", "0 workflow environments"],
            ["0", "0 recorded · 0 saved drafts"],
            ["0", "Saved comparison reports"],
            ["0", "Enabled endpoints · checked on request"],
        ]);
    });

    it("counts datasets, runs, reports and enabled endpoints", () => {
        const s = {
            ...empty(),
            workspace: {
                tenant: "synthetic",
                errors: [],
                artifacts: [
                    { kind: "datasets", id: "a" },
                    { kind: "datasets", id: "b" },
                    { kind: "snapshots", id: "c" },
                ],
            },
            environments: { items: [{}], errors: [] },
            trainingDrafts: { items: [{}], errors: [], truncated: false },
            trainingRecords: {
                ...freshRecords().trainingRecords,
                items: [{}, {}],
            },
            reports: [{}, {}],
            environmentReports: [{}],
            endpoints: [{ enabled: true }, { enabled: false }],
        } as never;
        (s as { managed: { items: unknown[] } }).managed.items = [{}, {}, {}];
        expect(overviewStats(s).map((stat) => [stat.value, stat.note])).toEqual(
            [
                ["2", "1 workflow environment"],
                ["3", "2 recorded · 1 saved draft"],
                ["3", "Saved comparison reports"],
                ["1", "Enabled endpoints · checked on request"],
            ],
        );
        expect(enabledEndpoints(s)).toBe(1);
    });

    it("shows a dash for training runs when the run read failed", () => {
        const s = empty();
        s.managed.items = [{}] as never;
        s.managed.error = "Training runs could not be loaded.";
        expect(overviewStats(s)[1].value).toBe("—");
    });
});

describe("trainingReadiness", () => {
    it("names each managed training state as the original Studio did", () => {
        expect(trainingReadiness({ catalog: null, error: "" })).toEqual({
            status: "Not checked",
            tone: "",
            hint: "Training readiness has not been checked.",
        });
        expect(
            trainingReadiness({ catalog: null, error: "Read failed." }),
        ).toEqual({ status: "Check failed", tone: "", hint: "Read failed." });
        expect(
            trainingReadiness({
                catalog: {
                    models: [],
                    available: false,
                    reason: "No compute.",
                },
                error: "",
            }),
        ).toEqual({ status: "Not configured", tone: "", hint: "No compute." });
        expect(
            trainingReadiness({
                catalog: {
                    models: [],
                    available: true,
                    execution: "local-qualification",
                },
                error: "",
            }),
        ).toEqual({ status: "Local test only", tone: "", hint: "" });
        expect(
            trainingReadiness({
                catalog: {
                    models: [],
                    available: true,
                    execution: "aws-sagemaker",
                },
                error: "",
            }),
        ).toEqual({ status: "Connected", tone: "good", hint: "" });
    });

    it("prefers the read error over an available catalog", () => {
        expect(
            trainingReadiness({
                catalog: { models: [], available: true },
                error: "Training runs could not be loaded.",
            }),
        ).toEqual({
            status: "Check failed",
            tone: "",
            hint: "Training runs could not be loaded.",
        });
    });
});

it("counts only pending corrections and titles the training panel", () => {
    expect(
        pendingReviews({
            corrections: [
                { status: "pending" },
                { status: "approved" },
                { status: "pending" },
            ],
        }),
    ).toBe(2);
    const s = empty();
    expect(trainingPanelTitle(s)).toBe("Training");
    s.trainingDrafts.items = [{}] as never;
    expect(trainingPanelTitle(s)).toBe("Continue a draft");
    s.managed.items = [{}] as never;
    expect(trainingPanelTitle(s)).toBe("Training runs");
});
