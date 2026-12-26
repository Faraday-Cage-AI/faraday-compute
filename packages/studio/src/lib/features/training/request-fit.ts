import { managedMicros } from "./managed.ts";
import type { CapacityBlock, ManagedWorkflow } from "./types.ts";

export interface RequestFit {
    serving_requests: number;
    inference_hold_usd: string;
    total_hold_usd: string;
}

/** A suggestion can only reduce the request line of this exact preview. */
export function checkedFit(
    fit: RequestFit | undefined,
    plan:
        | {
              serving_requests: number;
              limits_usd: Pick<
                  ManagedWorkflow["limits_usd"],
                  "requests" | "combined"
              >;
          }
        | undefined,
    count: unknown,
    checks: CapacityBlock[] | undefined,
    saveAfterEvaluation: boolean,
): RequestFit | undefined {
    if (
        !fit ||
        !plan ||
        typeof count !== "number" ||
        !Number.isSafeInteger(count) ||
        plan.serving_requests !== count ||
        !Number.isSafeInteger(fit.serving_requests) ||
        fit.serving_requests < (saveAfterEvaluation ? 0 : 1) ||
        fit.serving_requests >= count ||
        !checks?.length ||
        checks.some(
            ({ reason }) =>
                !["requests", "workspace", "project"].includes(reason),
        )
    )
        return;

    const limits = plan.limits_usd;
    if (
        ![
            limits.requests,
            limits.combined,
            fit.inference_hold_usd,
            fit.total_hold_usd,
        ].every(
            (amount) =>
                typeof amount === "string" && /^\d{1,16}\.\d{6}$/.test(amount),
        )
    )
        return;
    const requests = managedMicros(limits.requests);
    const total = managedMicros(limits.combined);
    const adjusted = managedMicros(fit.inference_hold_usd);
    if (
        requests > 0n &&
        total >= requests &&
        requests * BigInt(fit.serving_requests) === adjusted * BigInt(count) &&
        total - requests + adjusted === managedMicros(fit.total_hold_usd)
    )
        return fit;
}

export interface GuidedReview {
    training_pricing?: import("./training-pricing.ts").TrainingPricing;
    stage_budget?: import("./stage-budget.ts").StageBudget;
    launch_blocked?: CapacityBlock;
    launch_blockers?: CapacityBlock[];
    workflow?: ManagedWorkflow;
    request_fit?: RequestFit;
    request: {
        instance_type?: string;
        serving_requests: number;
        serving_seconds: number;
        training_timeout_seconds?: number;
    };
}

/** Only offer an adjustment when the guide can display and edit it. */
export function guidedFit(quote: GuidedReview | null, canSave?: boolean) {
    if (
        !canSave ||
        !quote?.launch_blocked ||
        quote.launch_blocked.reason !== quote.launch_blockers?.[0]?.reason ||
        !quote.workflow?.stages?.evaluation ||
        quote.workflow.engine === "reward"
    )
        return;
    return checkedFit(
        quote.request_fit,
        quote.workflow,
        quote.request.serving_requests,
        quote.launch_blockers,
        canSave,
    );
}

/** Only deployment and budget may change on a suggested reduction. */
export function matchesReduction(
    before: GuidedReview,
    after: GuidedReview,
    seconds = 0,
) {
    const prior = before.workflow;
    const next = after.workflow;
    return (
        !!prior &&
        !!next?.version_sha256 &&
        next.version_sha256 !== prior.version_sha256 &&
        next.profile_sha256 === prior.profile_sha256 &&
        next.serving_requests ===
            (seconds ? 0 : before.request_fit?.serving_requests) &&
        next.serving_requests === after.request.serving_requests &&
        next.stages?.data === prior.stages.data &&
        next.stages?.training === prior.stages.training &&
        next.stages?.evaluation === prior.stages.evaluation &&
        (seconds
            ? before.stage_budget?.stage_limit_seconds === seconds &&
              after.request.training_timeout_seconds === seconds &&
              after.request.serving_seconds === seconds &&
              next.limits_usd.requests === "0.000000" &&
              next.limits_usd.combined === before.stage_budget.total_hold_usd
            : after.request.serving_seconds ===
                  before.request.serving_seconds &&
              after.request.training_timeout_seconds ===
                  before.request.training_timeout_seconds)
    );
}
