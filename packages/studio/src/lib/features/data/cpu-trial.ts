import type { EvalCheck } from "./eval-check.ts";

type Score = { correct: number; p50_ms: number; p95_ms: number };
export type Prediction = { baseline: string | null; candidate: string | null };
export type TrialCase = Prediction & {
    input: string;
    expected: string;
    new_wording: boolean | null;
    baseline_correct: boolean;
    candidate_correct: boolean;
};
export const methods = {
    field_reader: "Field reader",
    word_classifier: "Word classifier",
    order_tree: "Stock and QA classifier",
    numeric_comparison: "Number comparison",
} as const;
export type Trial = {
    dataset_id: string;
    previous_dataset?: string | null;
    labels?: string[];
    dev_sha256: string;
    mode: "labels" | "records";
    method: keyof typeof methods;
    evidence_kind: string;
    split: "dev";
    train: number;
    dev: number;
    test_reserved: number;
    provider_requests: 0;
    retained: false;
    fixed: number;
    regressed: number;
    fit_ms: number;
    baseline: Score;
    candidate: Score;
    new_wording: {
        count: number;
        baseline_correct: number;
        candidate_correct: number;
    } | null;
    examples: TrialCase[];
    rule?: {
        left: string;
        right: string;
        above: string;
        below: string;
        inclusive: boolean;
    };
};
export type ProbeResult = Pick<
    Trial,
    | "dataset_id"
    | "previous_dataset"
    | "dev_sha256"
    | "mode"
    | "method"
    | "provider_requests"
    | "retained"
> & {
    prediction: Prediction;
};

export function canTry(report: EvalCheck) {
    return (
        !report.practice &&
        ((report.cpu_trial === "labels" && report.metric === "exact_match") ||
            (report.cpu_trial === "records" && report.metric === "json_match"))
    );
}
function validTime(n: number) {
    return Number.isFinite(n) && n >= 0;
}
function answer(s: unknown) {
    return s === null || typeof s === "string";
}
function validPair(p: Prediction | undefined) {
    return !!p && answer(p.baseline) && answer(p.candidate);
}

function validWording(result: Trial) {
    const scores = result.new_wording;
    if (result.method !== "word_classifier")
        return (
            scores === null &&
            result.examples.every((r) => r.new_wording === null)
        );
    if (
        !scores ||
        !result.examples.every((r) => typeof r.new_wording === "boolean")
    )
        return false;
    const fresh = result.examples.filter((r) => r.new_wording);
    return (
        scores.count === fresh.length &&
        scores.baseline_correct ===
            fresh.filter((r) => r.baseline_correct).length &&
        scores.candidate_correct ===
            fresh.filter((r) => r.candidate_correct).length
    );
}

// Keep the development rows, split, method and aggregate scores bound to the same run.
export function verifyTrial(result: Trial, report: EvalCheck) {
    const rows = result?.examples;
    if (
        !canTry(report) ||
        !result ||
        result.dataset_id !== report.dataset_id ||
        (result.previous_dataset ?? null) !==
            (report.previous_dataset ?? null) ||
        (result.labels !== undefined &&
            ((result.method !== "word_classifier" &&
                result.method !== "order_tree") ||
                !Array.isArray(result.labels) ||
                result.labels.length < 2 ||
                result.labels.length > 32 ||
                new Set(result.labels).size !== result.labels.length ||
                result.labels.some(
                    (s) =>
                        typeof s !== "string" ||
                        !s.trim() ||
                        [...s].length > 64,
                ))) ||
        result.dev_sha256 !== report.dev_sha256 ||
        result.split !== "dev" ||
        result.evidence_kind !== report.evidence_kind ||
        result.mode !== report.cpu_trial ||
        !Object.hasOwn(methods, result.method) ||
        (result.mode === "records") !== (result.method === "field_reader") ||
        result.train !== report.counts.train ||
        result.dev !== report.counts.dev ||
        result.test_reserved !== report.counts.test ||
        result.retained !== false ||
        result.provider_requests !== 0 ||
        !validTime(result.fit_ms) ||
        (result.method === "numeric_comparison"
            ? !result.rule ||
              typeof result.rule.inclusive !== "boolean" ||
              [
                  result.rule.left,
                  result.rule.right,
                  result.rule.above,
                  result.rule.below,
              ].some((v) => typeof v !== "string" || !v.trim()) ||
              result.rule.left === result.rule.right ||
              result.rule.above === result.rule.below
            : result.rule !== undefined) ||
        !Array.isArray(rows) ||
        rows.length !== result.dev ||
        rows.some(
            (r) =>
                !validPair(r) ||
                typeof r.input !== "string" ||
                typeof r.expected !== "string" ||
                typeof r.baseline_correct !== "boolean" ||
                typeof r.candidate_correct !== "boolean" ||
                (r.baseline === null && r.baseline_correct) ||
                (r.candidate === null && r.candidate_correct),
        ) ||
        !validWording(result) ||
        result.fixed !==
            rows.filter((r) => r.candidate_correct && !r.baseline_correct)
                .length ||
        result.regressed !==
            rows.filter((r) => r.baseline_correct && !r.candidate_correct)
                .length ||
        (["baseline", "candidate"] as const).some((k) => {
            const score = result[k];
            return (
                !score ||
                !validTime(score.p50_ms) ||
                !validTime(score.p95_ms) ||
                score.p95_ms < score.p50_ms ||
                score.correct !==
                    rows.filter(
                        (r) =>
                            r[
                                k === "baseline"
                                    ? "baseline_correct"
                                    : "candidate_correct"
                            ],
                    ).length
            );
        })
    )
        throw new Error("The comparison changed. Check the dataset again.");
    return result;
}
export function verifyPrediction(response: ProbeResult, run: Trial) {
    if (
        !response ||
        response.dataset_id !== run.dataset_id ||
        (response.previous_dataset ?? null) !==
            (run.previous_dataset ?? null) ||
        response.dev_sha256 !== run.dev_sha256 ||
        response.mode !== run.mode ||
        response.method !== run.method ||
        response.provider_requests !== 0 ||
        response.retained !== false ||
        !validPair(response.prediction)
    )
        throw new Error("The method changed. Reopen this dataset.");
    return response.prediction;
}
export function time(n: number) {
    if (n === 0) return "0 ms";
    if (n < 0.001) return "<0.001 ms";
    return Number(n.toFixed(n < 1 ? 3 : 1)) + " ms";
}

export function outcome(row: TrialCase) {
    if (row.candidate_correct) return row.baseline_correct ? "both" : "fixed";
    return row.baseline_correct ? "regressed" : "missed";
}
