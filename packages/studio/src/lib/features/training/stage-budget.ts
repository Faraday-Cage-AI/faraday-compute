import { supportsSavedServing } from "./customer-compute.ts";
import { managedCost, managedMicros } from "./managed.ts";
import type { GuidedReview } from "./request-fit.ts";
import type { ManagedCatalog } from "./types.ts";

export interface StageBudget {
    minimum_compute_usd: string;
    minimum_shortfall_usd: string;
    stage_limit_seconds?: number;
    serving_requests?: number;
    compute_hold_usd?: string;
    total_hold_usd?: string;
}

export function stageDuration(seconds: number) {
    const whole = Math.floor(seconds / 60);
    const rest = seconds % 60;
    return rest ? `${whole} min ${rest} sec` : `${whole} min`;
}

/** Only offer a time change for the same text job, using the operator's full rate. */
export function guidedTime(
    quote: GuidedReview | null,
    catalog: ManagedCatalog | null,
) {
    const timing = quote?.stage_budget;
    const plan = quote?.workflow;
    const checks = quote?.launch_blockers;
    const rate = catalog?.compute_rate;
    const cleanup = rate?.cleanup_seconds;
    if (
        !timing ||
        !quote ||
        !plan?.stages?.evaluation ||
        plan.engine !== "text" ||
        !checks?.length ||
        !quote.launch_blocked ||
        quote.launch_blocked.reason !== checks[0].reason ||
        !catalog?.save_after_evaluation ||
        !supportsSavedServing(catalog) ||
        !rate ||
        typeof cleanup !== "number" ||
        !Number.isSafeInteger(cleanup) ||
        (catalog.execution === "kubernetes"
            ? cleanup !== 0
            : cleanup < 1800 || cleanup > 3600) ||
        plan.serving_requests !== quote.request.serving_requests ||
        quote.request_fit
    )
        return;
    const before = quote.request;
    const secs = timing.stage_limit_seconds;
    const money = (x?: string): x is string =>
        typeof x === "string" && /^\d{1,16}(?:\.\d{1,6})?$/.test(x);
    const limits = plan.limits_usd;
    if (
        !limits ||
        ![
            rate.hourly_usd,
            rate.run_overhead_usd,
            limits.training,
            limits.evaluation_and_serving,
            limits.requests,
            limits.combined,
            limits.archive ?? "0",
            timing.minimum_compute_usd,
            timing.minimum_shortfall_usd,
        ].every(money)
    )
        return;
    const cost = (seconds: number) =>
        managedMicros(
            managedCost(
                rate.hourly_usd,
                seconds + cleanup,
                rate.run_overhead_usd,
            ),
        ) + managedMicros(managedCost(rate.hourly_usd, seconds + cleanup));
    const archive = managedMicros(limits.archive ?? "0");
    const compute =
        managedMicros(limits.training) +
        managedMicros(limits.evaluation_and_serving);
    const requests = managedMicros(limits.requests);
    const minimum = cost(60);
    if (
        minimum !== managedMicros(timing.minimum_compute_usd) ||
        compute + archive + requests !== managedMicros(limits.combined)
    )
        return;

    let ceiling = compute;
    for (const check of checks) {
        if (check.reason === "active_runs" || check.reason === "model_files")
            return;
        if (check.reason === "requests") continue;
        const over = check.over_limit_usd ?? "0";
        if (
            !["compute", "project", "workspace"].includes(check.reason) ||
            !money(check.required_usd) ||
            !money(check.available_usd) ||
            !money(check.shortfall_usd) ||
            !money(over)
        )
            return;
        const required = managedMicros(check.required_usd);
        const available = managedMicros(check.available_usd);
        const gap = managedMicros(check.shortfall_usd);
        const excess = managedMicros(over);
        // A monthly cap can also include a storage increment for this scope.
        const affected = compute + (check.reason === "compute" ? 0n : requests);
        if (
            required < affected ||
            gap <= 0n ||
            (available > 0n && excess > 0n) ||
            required - available + excess !== gap
        )
            return;
        const remaining = affected - gap;
        if (remaining < ceiling) ceiling = remaining;
    }
    if (ceiling >= compute) return;
    if (ceiling < minimum) {
        if (
            secs === undefined &&
            minimum - ceiling === managedMicros(timing.minimum_shortfall_usd)
        )
            return timing;
        return;
    }
    const maximum = Math.min(
        before.training_timeout_seconds ?? 0,
        before.serving_seconds,
        900,
    );
    if (
        !Number.isSafeInteger(maximum) ||
        !secs ||
        !Number.isSafeInteger(secs) ||
        secs < 60 ||
        secs > maximum ||
        timing.serving_requests !== 0 ||
        !money(timing.compute_hold_usd) ||
        !money(timing.total_hold_usd) ||
        managedMicros(timing.minimum_shortfall_usd) !== 0n
    )
        return;
    const hold = cost(secs);
    if (
        hold > ceiling ||
        (secs < maximum && cost(secs + 1) <= ceiling) ||
        hold !== managedMicros(timing.compute_hold_usd) ||
        hold + archive !== managedMicros(timing.total_hold_usd)
    )
        return;
    return timing;
}
