import { managedMicros } from "#lib/features/training/managed.ts";
import type { Observation, EvaluationSettings } from "./comparison.ts";
import { sameSettings } from "./matched-test.ts";

export interface CheckLimit {
    seconds: number;
    hold_usd: string;
}
type CheckTotal = { hold_usd: string; shortfall_usd: string };
interface PlannedCheck {
    run_id: string;
    evaluation_run_id: string;
    model_sha256: string;
    state: "graded" | "needs_check";
    standard: CheckLimit | null;
    shorter: CheckLimit | null;
}
export interface CheckpointPlan {
    profile_sha256: string;
    dataset_id: string;
    test_sha256: string;
    grader_sha256: string;
    settings_sha256: string;
    held_out_cases: number;
    settings: EvaluationSettings;
    checks: PlannedCheck[];
    standard: CheckTotal;
    shorter: CheckTotal | null;
    serving_requests: number;
    reserved: boolean;
}

const priced = (value: string) =>
    typeof value === "string" && /^(0|[1-9]\d{0,13})\.\d{6}$/.test(value);

export function matchesPlan(
    plan: CheckpointPlan,
    sides: Observation[],
    dataset: string,
    profile: string,
    seconds: number,
) {
    const valid = (limit: CheckLimit) =>
        Number.isSafeInteger(limit.seconds) &&
        limit.seconds >= 60 &&
        priced(limit.hold_usd) &&
        managedMicros(limit.hold_usd) > 0n;
    const total = (amount: CheckTotal, shorter = false) =>
        priced(amount.hold_usd) &&
        priced(amount.shortfall_usd) &&
        managedMicros(amount.hold_usd) ===
            plan.checks.reduce((sum, item) => {
                const limit = (shorter && item.shorter) || item.standard;
                return sum + (limit ? managedMicros(limit.hold_usd) : 0n);
            }, 0n);

    return (
        plan?.reserved === false &&
        plan.serving_requests === 0 &&
        plan.profile_sha256 === profile &&
        plan.dataset_id === dataset &&
        /^[a-f0-9]{64}$/.test(plan.grader_sha256) &&
        /^[a-f0-9]{64}$/.test(plan.settings_sha256) &&
        Array.isArray(plan.checks) &&
        plan.checks.length === sides.length &&
        sides.every((side, i) => {
            const check = plan.checks[i];
            if (
                check?.run_id !== side.run_id ||
                check.evaluation_run_id !== side.evaluation_run_id ||
                check.model_sha256 !== side.model_sha256 ||
                side.scores?.total !== plan.held_out_cases ||
                side.test_sha256 !== plan.test_sha256 ||
                !sameSettings(side.settings, plan.settings)
            )
                return false;
            if (
                side.receipt_verified &&
                side.grader_sha256 === plan.grader_sha256 &&
                side.settings_sha256 === plan.settings_sha256
            )
                return (
                    check.state === "graded" &&
                    check.standard === null &&
                    check.shorter === null
                );
            return (
                check.state === "needs_check" &&
                check.standard &&
                valid(check.standard) &&
                check.standard.seconds === seconds &&
                (check.shorter === null ||
                    (valid(check.shorter) &&
                        check.shorter.seconds < seconds &&
                        managedMicros(check.shorter.hold_usd) <
                            managedMicros(check.standard.hold_usd)))
            );
        }) &&
        total(plan.standard) &&
        (plan.checks.some((c) => c.shorter)
            ? !!plan.shorter && total(plan.shorter, true)
            : plan.shorter === null)
    );
}
