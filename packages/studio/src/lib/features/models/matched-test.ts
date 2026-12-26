import { managedMicros } from "#lib/features/training/managed.ts";
import {
    checkedComparison,
    differentSettings,
    validSettings,
    type Comparison,
    type EvaluationSettings,
} from "./comparison.ts";
import { recoveredGrade } from "./session.ts";
import type { TrainedModel } from "./types.ts";

export interface MatchedTest {
    models: Record<string, string>;
    test_sha256: string;
    settings: EvaluationSettings;
}
interface Progress {
    run_id: string;
    state: "active" | "ready" | "graded" | "retry";
    evaluation_run_id: string | null;
    refresh_reason?: "execution_changed" | "grader_changed" | null;
}
export interface MatchReview {
    matched_test: MatchedTest;
    max_input_tokens?: number;
    baseline: Progress;
    candidate: Progress;
    comparison: Comparison | null;
}

export function canMatch(
    a: TrainedModel | undefined,
    b: TrainedModel | undefined,
    result: Comparison,
) {
    return (
        a &&
        b &&
        a.source.kind === "datasets" &&
        a.source.id &&
        a.source.id === b.source.id &&
        a.model_sha256 !== b.model_sha256 &&
        [a, b].every(
            (m) =>
                m.access.allowed &&
                !m.serving_from &&
                ((m.phase === "stopped" && m.evaluation?.gate_passed) ||
                    (m.phase === "failed" &&
                        (m.capacity_retry ||
                            m.first_evaluation ||
                            recoveredGrade(m) ||
                            // Inventory hides retry actions while a private check runs.
                            (m.serving_session &&
                                m.serving.evaluation_only === "checkpoint")))),
        ) &&
        result.baseline.metric === result.candidate.metric &&
        [result.baseline, result.candidate].every(
            (s) =>
                s.latency_unit === "case" &&
                s.raw_order_minimum == null &&
                s.settings,
        ) &&
        !result.reasons.includes("different_tests")
    );
}

// The execution digest also covers the worker and batch size. A changed
// digest still blocks ranking, but these requests can be repeated once per
// model on the current worker without creating a pair-specific evaluation.
export function reusableTest(
    a: TrainedModel | undefined,
    b: TrainedModel | undefined,
    result: Comparison,
) {
    const { baseline: x, candidate: y } = result;
    return !!(
        a &&
        b &&
        canMatch(a, b, result) &&
        a.training?.max_length === b.training?.max_length &&
        result.reasons.every((r) =>
            [
                "different_settings",
                "missing_grader",
                "different_graders",
                "unverified_receipt",
            ].includes(r),
        ) &&
        !differentSettings(x, y).length &&
        x.test_sha256 &&
        /^[a-f0-9]{64}$/.test(x.test_sha256) &&
        x.test_sha256 === y.test_sha256 &&
        [a, b].every((model, i) => {
            const side = i === 0 ? x : y;
            return (
                model.phase === "stopped" &&
                model.source.evidence_kind === "synthetic" &&
                model.evaluation?.dataset_sha256 === x.test_sha256 &&
                model.held_out_cases != null &&
                Number.isSafeInteger(model.held_out_cases) &&
                model.held_out_cases === model.evaluation.total &&
                !!side.settings &&
                side.settings.max_samples >= model.held_out_cases &&
                side.scores?.total === model.evaluation.total &&
                !!model.base_sha256 &&
                !model.serving_session &&
                !model.serving.session_id &&
                !model.serving.available
            );
        })
    );
}

export function sameSettings(
    a: EvaluationSettings | undefined | null,
    b: EvaluationSettings,
) {
    return (
        a?.metric === b.metric &&
        a.min_score === b.min_score &&
        a.max_samples === b.max_samples &&
        a.max_tokens === b.max_tokens &&
        a.request_timeout_seconds === b.request_timeout_seconds
    );
}

// A matched check can use a different run from the score on the previous
// screen. Only carry the counts over when the saved receipt is the same.
export function reusedScore(
    item: Progress,
    test: MatchedTest,
    side: Comparison["baseline"],
) {
    return item.state === "graded" &&
        side.receipt_verified &&
        side.run_id === item.run_id &&
        side.model_sha256 === test.models[item.run_id] &&
        side.evaluation_run_id === item.evaluation_run_id &&
        side.test_sha256 === test.test_sha256 &&
        side.scores?.total === test.settings.max_samples &&
        sameSettings(side.settings, test.settings)
        ? side.scores
        : null;
}

export function checkMatch(
    review: MatchReview,
    a: TrainedModel,
    b: TrainedModel,
    original: Comparison,
    workspace: string,
) {
    const t = review.matched_test;
    const s = t.settings;
    const x = original.baseline.settings,
        y = original.candidate.settings;
    const items = [review.baseline, review.candidate];
    const cap = review.max_input_tokens;
    const left = a.training?.max_length,
        right = b.training?.max_length;
    if (
        !x ||
        !y ||
        (cap !== undefined &&
            (!Number.isSafeInteger(cap) ||
                cap < Math.max(16, s.max_tokens) ||
                cap > 32768)) ||
        (left !== undefined &&
            right !== undefined &&
            cap !== (left === right ? undefined : Math.min(left, right))) ||
        !validSettings({ metric: s.metric, settings: s }) ||
        s.metric !== x.metric ||
        s.metric !== y.metric ||
        s.min_score !== Math.max(x.min_score, y.min_score) ||
        s.max_tokens !== Math.min(x.max_tokens, y.max_tokens) ||
        s.request_timeout_seconds !==
            Math.min(x.request_timeout_seconds, y.request_timeout_seconds) ||
        s.max_samples > Math.min(x.max_samples, y.max_samples) ||
        !/^[0-9a-f]{64}$/.test(t.test_sha256) ||
        Object.keys(t.models).length !== 2 ||
        ![a, b].every((m, i) => {
            const test =
                m.first_evaluation?.test_sha256 ?? m.evaluation?.dataset_sha256;
            const item = items[i];
            return (
                !!m.model_sha256 &&
                t.models[m.id] === m.model_sha256 &&
                (!test || test === t.test_sha256) &&
                (m.held_out_cases == null ||
                    m.held_out_cases === s.max_samples) &&
                (!m.first_evaluation ||
                    m.first_evaluation.held_out === s.max_samples) &&
                item.run_id === m.id &&
                ["ready", "retry", "active", "graded"].includes(item.state) &&
                (item.refresh_reason == null ||
                    (item.state === "retry" &&
                        ["execution_changed", "grader_changed"].includes(
                            item.refresh_reason,
                        ))) &&
                (item.state === "ready"
                    ? item.evaluation_run_id === null
                    : /^[0-9a-f]{32}$/.test(item.evaluation_run_id ?? ""))
            );
        }) ||
        items.every((i) => i.state === "graded") !== !!review.comparison
    )
        throw new Error("Test settings changed. Reopen this comparison.");
    if (review.comparison) {
        const c = checkedComparison(review.comparison, a, b, true, workspace);
        if (
            ![c.baseline, c.candidate].every((side, i) =>
                reusedScore(items[i], t, side),
            )
        )
            throw new Error("These scores don't match the shared test.");
    }
    return review;
}

export interface MatchedQuote {
    matched_test?: MatchedTest;
    max_input_tokens?: number;
    remaining_checks?: number;
    remaining_hold_usd?: string;
    pair_fits_budget?: boolean;
}
export function validMatchQuote(
    q: MatchedQuote & {
        max_serving_usd: string;
        max_samples: number;
        metric?: string;
    },
    expected: MatchedTest,
    count: number,
    inputLimit?: number,
) {
    const t = q.matched_test;
    return (
        t &&
        Object.keys(t.models).length === 2 &&
        Object.entries(expected.models).every(
            ([id, sha]) => t.models[id] === sha,
        ) &&
        t.test_sha256 === expected.test_sha256 &&
        sameSettings(t.settings, expected.settings) &&
        q.max_input_tokens === inputLimit &&
        q.max_samples === expected.settings.max_samples &&
        q.metric === expected.settings.metric &&
        (count === 1 || count === 2) &&
        q.remaining_checks === count &&
        typeof q.pair_fits_budget === "boolean" &&
        typeof q.remaining_hold_usd === "string" &&
        /^[0-9]{1,12}\.\d{6}$/.test(q.remaining_hold_usd) &&
        managedMicros(q.remaining_hold_usd) ===
            managedMicros(q.max_serving_usd) * BigInt(count)
    );
}

export interface PairLimit {
    seconds: number;
    hold_usd: string;
    remaining_hold_usd: string;
    shortfall_usd: string;
}
export interface MatchPlan extends MatchReview {
    profile_sha256: string;
    remaining_checks: number;
    standard: PairLimit | null;
    shorter: PairLimit | null;
    reserved: false;
    serving_requests: 0;
}

export function validMatchPlan(
    plan: MatchPlan,
    profile: string,
    seconds: number,
) {
    const sides = [plan.baseline, plan.candidate];
    const remaining = sides.filter((i) => i.state !== "graded").length;
    const amount = (s: string) =>
        typeof s === "string" && /^(0|[1-9]\d{0,13})\.\d{6}$/.test(s);
    const valid = (price: PairLimit) =>
        Number.isSafeInteger(price.seconds) &&
        price.seconds >= 60 &&
        amount(price.hold_usd) &&
        managedMicros(price.hold_usd) > 0n &&
        amount(price.shortfall_usd) &&
        amount(price.remaining_hold_usd) &&
        managedMicros(price.remaining_hold_usd) ===
            BigInt(remaining) * managedMicros(price.hold_usd);
    return (
        plan.profile_sha256 === profile &&
        plan.serving_requests === 0 &&
        plan.reserved === false &&
        plan.remaining_checks === remaining &&
        !sides.some((i) => i.state === "active") &&
        (remaining === 0
            ? plan.standard === null && plan.shorter === null
            : !!plan.standard &&
              valid(plan.standard) &&
              plan.standard.seconds === seconds &&
              (plan.shorter === null ||
                  (valid(plan.shorter) &&
                      plan.shorter.seconds < seconds &&
                      managedMicros(plan.shorter.hold_usd) <
                          managedMicros(plan.standard.hold_usd))))
    );
}
