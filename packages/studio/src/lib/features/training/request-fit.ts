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
