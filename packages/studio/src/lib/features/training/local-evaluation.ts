import { sha256 } from "../data/logic.ts";
import {
    cleanUpload,
    independent,
    parseUpload,
    suggest,
    type ParsedUpload,
} from "../data/upload.ts";
import {
    isRelease,
    validReview,
    type Comparison,
    type LabelName,
} from "./local-lora.ts";

export type Example = { prompt: string; expected: string };
type Guess = { label: string | null; ms: number };
export type Receipt = {
    review_qa?: number[];
    run_id: string;
    dataset_id: string;
    adapter_sha256: string;
    cases_sha256: string;
    seconds: number;
    retained: false;
    provider_requests: 0;
    predictions: { base: Guess; tuned: Guess }[];
    scores: {
        base_correct: number;
        tuned_correct: number;
        fixed: number;
        regressions: number;
    };
};

export type PairedReceipt = {
    review_sha256: string;
    earlier: Receipt;
    latest: Receipt;
};
export type ModelPair = {
    pin: string;
    earlier: { run: string; adapter: string };
    active: string;
};
export type Run = {
    dataset: string;
    run: string;
    adapter: string;
    labels: string[];
    names?: LabelName[];
};

export function openCases(text: string, name: string) {
    const file = parseUpload(text, name);
    if (file.inputs.length > 64)
        throw new Error("Use up to 64 cases in one file.");
    const { prompt, answer } = suggest(file.columns);
    return { file, prompt, answer };
}

export function prepareCases(
    file: ParsedUpload,
    prompt: string,
    answer: string,
    labels: string[],
) {
    if (!prompt || !answer || prompt === answer)
        return {
            warning:
                "Select different columns for the input and expected label.",
        };
    const cleaned = cleanUpload(
        file,
        { prompt, answer, group: independent },
        new Set(),
    );
    if (!cleaned)
        return {
            warning:
                "Select the input and expected label. Leave out private fields.",
        };
    const skipped = cleaned.skipped[0];
    if (skipped || cleaned.rows.length !== file.inputs.length) {
        return {
            warning: skipped
                ? "Row " +
                  skipped.row +
                  " · " +
                  skipped.reason +
                  ". Check the file. No cases were sent."
                : "Check every row. No cases were sent.",
        };
    }
    const encoder = new TextEncoder();
    for (const row of cleaned.rows) {
        if (
            encoder.encode(row.prompt).length > 384 ||
            row.prompt.includes("<|")
        )
            return {
                warning:
                    "Row " +
                    row.row +
                    " · Use plain inputs up to 384 UTF-8 bytes.",
            };
        if (!labels.includes(row.answer))
            return {
                warning:
                    "Row " +
                    row.row +
                    " · Use the original training label in the expected column.",
            };
    }
    return {
        cases: cleaned.rows.map(({ prompt, answer }) => ({
            prompt,
            expected: answer,
        })),
    };
}

export function caseDigest(cases: Example[]) {
    return sha256(
        new Blob([JSON.stringify(cases.map((x) => [x.prompt, x.expected]))]),
    );
}

const digest = /^[a-f0-9]{64}$/;
const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;

// Both the live receipt and a user-supplied reference must match this exact
// ordered case set. Recompute decisions locally instead of trusting file counts.
export function verifyReceipt(
    data: Receipt,
    cases: Example[],
    hash: string,
    run: Run,
    reference = false,
) {
    const fail = () => {
        throw new Error("Check the run and the order of the cases.");
    };
    const only = (obj: object, keys: string[]) =>
        Object.keys(obj).every((key) => keys.includes(key));
    if (
        !data ||
        !only(data, [
            "dataset_id",
            "run_id",
            "adapter_sha256",
            "cases_sha256",
            "review_qa",
            "predictions",
            "retained",
            "provider_requests",
            "seconds",
            "scores",
        ]) ||
        !only(data.scores, [
            "base_correct",
            "tuned_correct",
            "fixed",
            "regressions",
        ]) ||
        data.dataset_id !== run.dataset ||
        data.cases_sha256 !== hash ||
        !validReview(data.review_qa, cases.length) ||
        data.retained !== false ||
        data.provider_requests !== 0 ||
        !Number.isFinite(data.seconds) ||
        data.seconds < 0 ||
        typeof data.adapter_sha256 !== "string" ||
        !digest.test(data.adapter_sha256) ||
        typeof data.run_id !== "string" ||
        !uuid.test(data.run_id) ||
        (reference
            ? data.run_id === run.run
            : data.run_id !== run.run || data.adapter_sha256 !== run.adapter) ||
        !Array.isArray(data.predictions) ||
        data.predictions.length !== cases.length ||
        !cases.length
    )
        fail();
    let base = 0,
        tuned = 0,
        fixed = 0,
        regressions = 0;
    for (const [i, pair] of data.predictions.entries()) {
        if (!only(pair, ["base", "tuned"])) fail();
        for (const guess of [pair.base, pair.tuned]) {
            if (
                !guess ||
                !only(guess, ["label", "ms"]) ||
                (guess.label !== null && !run.labels.includes(guess.label)) ||
                !Number.isFinite(guess.ms) ||
                guess.ms < 0 ||
                guess.ms > 60000
            )
                fail();
        }
        const before = pair.base.label === cases[i].expected;
        const after = pair.tuned.label === cases[i].expected;
        if (before) base++;
        if (after) tuned++;
        if (!before && after) fixed++;
        if (before && !after) regressions++;
    }
    if (
        data.scores.base_correct !== base ||
        data.scores.tuned_correct !== tuned ||
        data.scores.fixed !== fixed ||
        data.scores.regressions !== regressions
    )
        fail();
}

export function verifyComparison(
    data: PairedReceipt,
    cases: Example[],
    hash: string,
    run: Run,
    pair: ModelPair,
) {
    if (
        !data ||
        Object.keys(data).some(
            (key) => !["review_sha256", "earlier", "latest"].includes(key),
        ) ||
        !digest.test(pair.pin) ||
        data.review_sha256 !== pair.pin ||
        pair.earlier.run === run.run ||
        (pair.active !== pair.earlier.run && pair.active !== run.run) ||
        data.earlier.seconds !== data.latest.seconds
    )
        throw new Error("Refresh the two models before comparing.");
    verifyReceipt(data.latest, cases, hash, run);
    verifyReceipt(data.earlier, cases, hash, { ...run, ...pair.earlier });
}

function score(data: Receipt, key: "base" | "tuned", examples: Example[]) {
    const times = data.predictions
        .map((row) => row[key].ms)
        .sort((a, b) => a - b);
    const n = times.length;
    return {
        correct: data.scores[key === "base" ? "base_correct" : "tuned_correct"],
        false_releases: data.predictions.filter(
            (pair, i) =>
                isRelease(pair[key].label) && examples[i].expected === "hold",
        ).length,
        p50_ms: (times[Math.floor((n - 1) / 2)] + times[Math.floor(n / 2)]) / 2,
        p95_ms: times[Math.ceil(n * 0.95) - 1],
    };
}

export type EvaluationComparison = Omit<
    Comparison,
    "train_seconds" | "previous"
> & {
    evaluation_seconds: number;
    previous?: { tuned: Comparison["tuned"]; review_qa?: number[] };
};

export function comparison(
    cases: Example[],
    labels: string[],
    data: Receipt,
    reference?: Receipt,
): EvaluationComparison {
    const rows = cases.map(({ prompt, expected }, i) => {
        const { base, tuned } = data.predictions[i];
        return {
            order: prompt,
            expected,
            base: base.label,
            tuned: tuned.label,
            base_ms: base.ms,
            tuned_ms: tuned.ms,
            previous: reference?.predictions[i].tuned.label,
            previous_ms: reference?.predictions[i].tuned.ms,
        };
    });
    return {
        review_qa: data.review_qa,
        base: score(data, "base", cases),
        tuned: score(data, "tuned", cases),
        adapter_sha256: data.adapter_sha256,
        rows,
        labels,
        evaluation_seconds: data.seconds,
        previous: reference
            ? {
                  tuned: score(reference, "tuned", cases),
                  review_qa: reference.review_qa,
              }
            : undefined,
    };
}
