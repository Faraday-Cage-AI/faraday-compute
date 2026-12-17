import { describe, expect, it } from "vitest";
import type { EvalCheck } from "./eval-check.ts";
import {
    canTry,
    outcome,
    verifyTrial,
    verifyPrediction,
    type Trial,
} from "./cpu-trial.ts";

const report: EvalCheck = {
    practice: false,
    dataset_id: "a".repeat(64),
    dev_sha256: "b".repeat(64),
    evidence_kind: "synthetic",
    counts: { train: 16, dev: 4, test: 5 },
    group_counts: { train: 16, dev: 4, test: 5 },
    cpu_trial: "labels",
    metric: "exact_match",
    split: "dev",
    model_requests: 0,
    engine: "recorded",
    harbor: null,
    controls: {
        checked: 4,
        correct_accepted: 4,
        wrong_rejected: 4,
        constant_hits: 2,
        distinct_train_answers: 2,
        distinct_dev_answers: 2,
    },
};
const trial: Trial = {
    dataset_id: report.dataset_id,
    dev_sha256: report.dev_sha256,
    mode: "labels",
    method: "word_classifier",
    evidence_kind: "synthetic",
    split: "dev",
    train: 16,
    dev: 4,
    test_reserved: 5,
    fit_ms: 10,
    retained: false,
    provider_requests: 0,
    baseline: { correct: 2, p50_ms: 0.2, p95_ms: 0.5 },
    candidate: { correct: 2, p50_ms: 0.23, p95_ms: 0.3 },
    new_wording: { count: 2, baseline_correct: 1, candidate_correct: 0 },
    fixed: 1,
    regressed: 1,
    examples: ["hold", "ship", "hold", "ship"].map((expected, i) => ({
        input: "case " + i,
        new_wording: i === 0 || i === 3,
        expected,
        baseline: "hold",
        candidate: i < 2 ? "ship" : "hold",
        baseline_correct: expected === "hold",
        candidate_correct: expected === (i < 2 ? "ship" : "hold"),
    })),
};
describe("CPU trials", () => {
    it("shows fixes and regressions even on a tie", () => {
        expect(verifyTrial(trial, report).examples.map(outcome)).toEqual([
            "regressed",
            "fixed",
            "both",
            "missed",
        ]);
        expect(canTry({ ...report, practice: true })).toBe(false);
        expect(canTry({ ...report, cpu_trial: "records" })).toBe(false);
        expect(canTry({ ...report, cpu_trial: undefined })).toBe(false);
    });
    it("rejects inconsistent scores and stale or out-of-scope data", () => {
        for (const bad of [
            { method: "numeric_comparison" },
            { method: "unknown" },
            { mode: "records" },
            { fixed: 0 },
            { new_wording: null },
            {
                new_wording: {
                    count: 2,
                    baseline_correct: 1,
                    candidate_correct: 2,
                },
            },
            {
                new_wording: {
                    count: 0,
                    baseline_correct: 1,
                    candidate_correct: 0,
                },
            },
            { regressed: 0 },
            { candidate: { ...trial.candidate, correct: 3 } },
            { baseline: { ...trial.baseline, p95_ms: 0.01 } },
            { fit_ms: NaN },
            { split: "test" },
            { retained: true },
            { provider_requests: 1 },
            { examples: trial.examples.slice(1) },
            { dataset_id: "b".repeat(64) },
            { dev_sha256: "c".repeat(64) },
            { test_reserved: 1 },
        ])
            expect(() =>
                verifyTrial({ ...trial, ...bad } as Trial, report),
            ).toThrow(/check the dataset/i);
    });
    it("keeps ad hoc predictions separate and pinned to the source", () => {
        const request = {
            dataset_id: trial.dataset_id,
            dev_sha256: trial.dev_sha256,
            mode: trial.mode,
            method: trial.method,
            retained: false,
            provider_requests: 0,
            prediction: { baseline: "hold", candidate: null },
        } as const;
        expect(verifyPrediction(request, trial)).toEqual(request.prediction);
        expect(() =>
            verifyPrediction({ ...request, method: "field_reader" }, trial),
        ).toThrow();
        expect(() =>
            verifyPrediction({ ...request, dev_sha256: "c".repeat(64) }, trial),
        ).toThrow();
    });
});
