import { verifyTrial, type Trial } from "./cpu-trial.ts";
import type { EvalCheck } from "./eval-check.ts";
import type { Validation } from "./trial-checks.ts";
import type { DataArtifact } from "./types.ts";

export type Addition = { prompt: string; answer: string; group?: string };
export type Revision = {
    preview_id: string;
    source_dataset: string;
    name: string;
    version: number;
    added: number;
    practice_before: number;
    practice_after: number;
    saved: boolean;
    comparison: Trial;
    validation?: Validation;
    dataset?: DataArtifact;
};

// Refit times can vary. The prior model's predictions and every development
// case must still match, including the order, even if two runs tie on accuracy.
export function verifyRevision(
    next: Revision,
    report: EvalCheck,
    trial: Trial,
    added: number,
    preview?: Revision,
) {
    const saved = next?.dataset;
    const review = saved?.training_review;
    if (
        !next ||
        !/^[0-9a-f]{64}$/.test(next.preview_id) ||
        next.preview_id === trial.dataset_id ||
        report.dataset_id !== trial.dataset_id ||
        next.source_dataset !== trial.dataset_id ||
        !Number.isInteger(next.version) ||
        next.version < 2 ||
        !/^[a-z][a-z0-9-]{0,62}$/.test(next.name) ||
        !next.name.endsWith("-v" + next.version) ||
        next.saved !== !!preview ||
        next.added !== added ||
        added < 1 ||
        added > 64 ||
        [next.practice_before, next.practice_after].some(
            (n) => !Number.isInteger(n) || n < 0 || n > added,
        ) ||
        (!preview && saved !== undefined) ||
        (preview &&
            (next.preview_id !== preview.preview_id ||
                next.name !== preview.name ||
                next.practice_before !== preview.practice_before ||
                next.practice_after !== preview.practice_after ||
                saved?.kind !== "datasets" ||
                saved.id !== preview.preview_id ||
                saved.name !== next.name ||
                saved.evidence_kind !== trial.evidence_kind ||
                saved.counts?.train !== trial.train + added ||
                saved.counts?.dev !== trial.dev ||
                saved.counts?.test !== trial.test_reserved ||
                review?.source_dataset !== trial.dataset_id ||
                review.version !== next.version ||
                review.added !== added))
    )
        throw new Error("This version changed. Review the examples again.");
    const comparison = verifyTrial(next.comparison, {
        ...report,
        dataset_id: next.preview_id,
        previous_dataset: trial.dataset_id,
        counts: { ...report.counts, train: trial.train + added },
    });
    if (
        comparison.method !== trial.method ||
        comparison.examples.some((row, i) => {
            const prior = trial.examples[i],
                approved = preview?.comparison.examples[i];
            return (
                !prior ||
                row.input !== prior.input ||
                row.expected !== prior.expected ||
                row.baseline !== prior.candidate ||
                row.baseline_correct !== prior.candidate_correct ||
                (!!approved &&
                    (approved.candidate !== row.candidate ||
                        approved.candidate_correct !== row.candidate_correct ||
                        approved.new_wording !== row.new_wording))
            );
        })
    )
        throw new Error(
            "The previous results changed. Check the dataset again.",
        );
    return next;
}
