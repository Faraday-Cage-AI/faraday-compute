import type { Studio } from "#lib/state/studio.svelte.ts";
import type { ArtifactManifest, DataArtifact } from "./types.ts";
import { benchmarkRequest } from "../environments/comparisons/benchmark-form.ts";
import type {
    ComparisonIssue,
    ComparisonPlan,
    ComparisonSpec,
} from "../environments/comparisons/types.ts";

/** Mirrors prepare_dataset. Existing results remain readable for these sources. */
export function benchmarkRestriction(version: ArtifactManifest) {
    if (version.trace_source || version.sources?.length !== 1)
        return "For a new comparison, use one approved source or build a workflow from reviewed traces.";
    if (
        Object.values(version.counts ?? {}).reduce((n, value) => n + value, 0) >
        1000
    )
        return "For a new comparison, choose up to 1,000 examples.";
    return "";
}

export interface BenchmarkSetup {
    model: string;
    improve: boolean;
    candidate?: string;
    deadline?: number;
}

const splits = ["train", "dev", "test"] as const;
type Counts = Record<(typeof splits)[number], number>;

interface Estimate {
    spec: ComparisonSpec;
    partition_size: number;
    unique_tasks_per_model: number;
    maximum_model_requests: number;
    maximum_hold_usd: string | null;
    reserved: false;
    retained: false;
    worker_accepting: boolean;
    issues: ComparisonIssue[];
}

function validEstimate(value: Estimate | undefined, count: number) {
    if (
        !value ||
        value.partition_size !== count ||
        value.reserved !== false ||
        value.retained !== false ||
        "approval_digest" in value ||
        "environment_id" in value ||
        value.spec?.blind_review ||
        value.spec?.evaluation_policy_id ||
        value.spec?.max_cases !== 5 ||
        (value.spec?.repetitions ?? 1) !== 1 ||
        (value.spec?.warmup_cases ?? 0) !== 0 ||
        "run_id" in value ||
        typeof value.worker_accepting !== "boolean" ||
        !Array.isArray(value.issues) ||
        !value.issues.every(
            (i) =>
                typeof i?.message === "string" && typeof i?.code === "string",
        )
    )
        return false;
    const amount = value.maximum_hold_usd;
    if (value.issues.some((i) => i.code === "missing_budget"))
        return amount === null;
    return (
        typeof amount === "string" && /^[0-9]{1,10}[.][0-9]{6}$/.test(amount)
    );
}

export interface EvalCheck {
    estimate?: Estimate;
    training_gaps?: boolean;
    cpu_trial?: "records" | "labels";
    previous_dataset?: string;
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
        new_wording?: number;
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

export const validTarget = (setup: BenchmarkSetup | null | undefined) =>
    !setup?.candidate || between(setup.deadline ?? 0, 1, 600000);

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
              preview?: boolean;
          }
        | { practice: { rows: unknown[] } },
    completed?: EvalCheck,
): Promise<EvalCheck> {
    const dataset = "dataset" in source ? source.dataset : undefined;
    const setup = "dataset" in source ? source.setup : null;
    const expectedDev = "dataset" in source ? source.expectedDev : undefined;
    const models = setup?.model ? [setup.model] : [];
    if (setup?.candidate) {
        if (
            !setup.model ||
            setup.candidate === setup.model ||
            setup.improve ||
            !validTarget(setup)
        )
            throw new Error(
                "Choose two different models and a time limit of 1 to 600,000 ms.",
            );
        models.push(setup.candidate);
    }
    const rounds = setup?.improve ? 3 : models.length;
    const benchmark = setup?.model
        ? benchmarkRequest(
              {
                  models,
                  ...(setup.candidate
                      ? { task_deadline_ms: setup.deadline }
                      : {}),
                  protocol: "direct_answer",
                  split: "dev",
                  max_cases: 5,
                  max_requests: 5 * rounds,
                  prompt_search: setup.improve,
              },
              studio.endpoints,
          )
        : undefined;
    const preview = "dataset" in source && !!source.preview;
    if (preview && !benchmark)
        throw new Error("Choose a model to preview the benchmark.");
    const result =
        completed ??
        (await studio.api<EvalCheck>(
            dataset
                ? "/v1/data/datasets/" +
                      dataset.id +
                      (preview
                          ? "/benchmark-preview"
                          : setup
                            ? "/benchmark-plan"
                            : "/eval-check")
                : "/v1/data/reviewed-uploads/practice",
            {
                method: "POST",
                timeoutMs: 90000,
                ...(setup
                    ? {
                          body: JSON.stringify({
                              ...(!preview
                                  ? { approve_retained_copy: true }
                                  : {}),
                              expected_dev_sha256: expectedDev,
                              benchmark,
                          }),
                      }
                    : {}),
                ...("practice" in source
                    ? { body: JSON.stringify(source.practice) }
                    : {}),
            },
        ));
    const c = result?.controls;
    const n = result?.counts?.dev;
    const plan = preview ? result?.estimate : result?.plan;
    if (
        !result ||
        (expectedDev && result.dev_sha256 !== expectedDev) ||
        (preview
            ? !!result.plan ||
              !!result.environment_id ||
              "run_id" in result ||
              "approval_digest" in result ||
              !validEstimate(result.estimate, n) ||
              result.estimate?.spec?.max_requests !== benchmark?.max_requests ||
              JSON.stringify(
                  result.estimate?.spec?.personal_providers ?? [],
              ) !== JSON.stringify(benchmark?.personal_providers ?? [])
            : !!result.estimate ||
              (setup
                  ? !digest.test(result.environment_id ?? "")
                  : !!result.environment_id)) ||
        (benchmark
            ? !plan ||
              (!preview &&
                  result.plan?.environment_id !== result.environment_id) ||
              plan.spec?.models?.length !== models.length ||
              plan.spec.models.some((name, i) => name !== models[i]) ||
              plan.spec.task_deadline_ms !== benchmark.task_deadline_ms ||
              plan.spec.split !== "dev" ||
              plan.spec.protocol !== "direct_answer" ||
              !!plan.spec.prompt_search !== setup?.improve ||
              plan.unique_tasks_per_model !== Math.min(5, n) ||
              plan.maximum_model_requests !== Math.min(5, n) * rounds ||
              (!preview && !digest.test(result.plan?.approval_digest ?? ""))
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
        (c.new_wording !== undefined && !between(c.new_wording, 0, n)) ||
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
