import type { Studio } from "#lib/state/studio.svelte.ts";
import type { DataArtifact } from "./types.ts";

const splits = ["train", "dev", "test"] as const;
type Counts = Record<(typeof splits)[number], number>;

export interface EvalCheck {
    dataset_id: string;
    practice: boolean;
    evidence_kind: string;
    counts: Counts;
    group_counts: Counts;
    split: "dev";
    metric: "json_match" | "exact_match";
    controls: {
        checked: number;
        correct_accepted: number;
        wrong_rejected: number;
        constant_hits: number;
        distinct_train_answers: number;
        distinct_dev_answers: number;
    };
    model_requests: 0;
    dev_sha256: string;
    engine: "harbor" | "recorded";
    harbor: { version: string; checked: number } | null;
}

const digest = /^[a-f0-9]{64}$/;
const between = (value: number, min: number, max: number) =>
    Number.isInteger(value) && value >= min && value <= max;

export async function checkDataset(
    studio: Studio,
    source:
        | {
              dataset: Pick<
                  DataArtifact,
                  "id" | "counts" | "metric" | "evidence_kind"
              >;
          }
        | { practice: { rows: unknown[] } },
): Promise<EvalCheck> {
    const dataset = "dataset" in source ? source.dataset : undefined;
    const result = await studio.api<EvalCheck>(
        dataset
            ? "/v1/data/datasets/" + dataset.id + "/eval-check"
            : "/v1/data/reviewed-uploads/practice",
        {
            method: "POST",
            timeoutMs: 90000,
            ...("practice" in source
                ? { body: JSON.stringify(source.practice) }
                : {}),
        },
    );
    const c = result?.controls;
    const n = result?.counts?.dev;
    if (
        !result ||
        !c ||
        result.split !== "dev" ||
        result.practice !== !dataset ||
        result.model_requests !== 0 ||
        !digest.test(result.dataset_id) ||
        !digest.test(result.dev_sha256) ||
        (dataset &&
            (result.dataset_id !== dataset.id ||
                (dataset.evidence_kind &&
                    dataset.evidence_kind !== result.evidence_kind) ||
                (dataset.metric && dataset.metric !== result.metric))) ||
        !["exact_match", "json_match"].includes(result.metric) ||
        !splits.every(
            (k) =>
                between(result.counts?.[k], 1, 1000) &&
                between(result.group_counts?.[k], 1, result.counts[k]) &&
                (!dataset?.counts || dataset.counts[k] === result.counts[k]),
        ) ||
        ("practice" in source &&
            (result.evidence_kind !== "synthetic" ||
                splits.reduce((sum, k) => sum + result.counts[k], 0) !==
                    source.practice.rows.length)) ||
        c.checked !== n ||
        c.correct_accepted !== n ||
        c.wrong_rejected !== n ||
        !between(c.constant_hits, 0, n) ||
        !between(c.distinct_dev_answers, 1, n) ||
        !between(c.distinct_train_answers, 1, result.counts.train) ||
        !(
            (result.engine === "recorded" && result.harbor === null) ||
            (result.engine === "harbor" &&
                result.harbor?.version &&
                result.harbor.checked === Math.min(3, n))
        )
    )
        throw new Error(
            "The evaluation check is incomplete or belongs to a different dataset. Retry the check.",
        );
    return result;
}
