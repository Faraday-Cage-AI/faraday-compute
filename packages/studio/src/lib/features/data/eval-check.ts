import type { Studio } from "#lib/state/studio.svelte.ts";
import type { DataArtifact } from "./types.ts";
import { benchmarkRequest } from "../environments/comparisons/benchmark-form.ts";
import type { ComparisonPlan } from "../environments/comparisons/types.ts";

export interface BenchmarkSetup {
    model: string;
    improve: boolean;
}

const splits = ["train", "dev", "test"] as const;
type Counts = Record<(typeof splits)[number], number>;

export interface EvalCheck {
    environment_id?: string;
    plan?: ComparisonPlan;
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
              setup?: BenchmarkSetup | null;
              expectedDev?: string;
          }
        | { practice: { rows: unknown[] } },
): Promise<EvalCheck> {
    const dataset = "dataset" in source ? source.dataset : undefined;
    const setup = "dataset" in source ? source.setup : null;
    const expectedDev = "dataset" in source ? source.expectedDev : undefined;
    const benchmark = setup?.model
        ? benchmarkRequest(
              {
                  models: [setup.model],
                  protocol: "direct_answer",
                  split: "dev",
                  max_cases: 5,
                  max_requests: setup.improve ? 15 : 5,
                  prompt_search: setup.improve,
              },
              studio.endpoints,
          )
        : undefined;
    const result = await studio.api<EvalCheck>(
        dataset
            ? "/v1/data/datasets/" +
                  dataset.id +
                  (setup ? "/benchmark-plan" : "/eval-check")
            : "/v1/data/reviewed-uploads/practice",
        {
            method: "POST",
            timeoutMs: 90000,
            ...(setup
                ? {
                      body: JSON.stringify({
                          approve_retained_copy: true,
                          expected_dev_sha256: expectedDev,
                          benchmark,
                      }),
                  }
                : {}),
            ...("practice" in source
                ? { body: JSON.stringify(source.practice) }
                : {}),
        },
    );
    const c = result?.controls;
    const n = result?.counts?.dev;
    const plan = result?.plan;
    if (
        !result ||
        (expectedDev && result.dev_sha256 !== expectedDev) ||
        (setup
            ? !digest.test(result.environment_id ?? "")
            : !!result.environment_id) ||
        (benchmark
            ? !plan ||
              plan.environment_id !== result.environment_id ||
              plan.spec?.models?.length !== 1 ||
              plan.spec.models[0] !== setup?.model ||
              plan.spec.split !== "dev" ||
              plan.spec.protocol !== "direct_answer" ||
              !!plan.spec.prompt_search !== setup?.improve ||
              plan.unique_tasks_per_model !== Math.min(5, n) ||
              plan.maximum_model_requests !==
                  Math.min(5, n) * (setup?.improve ? 3 : 1) ||
              !digest.test(plan.approval_digest ?? "")
            : !!plan) ||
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
