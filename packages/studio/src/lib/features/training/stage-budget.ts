import { supportsSavedServing } from "./customer-compute.ts";
import { managedCost, managedMicros } from "./managed.ts";
import type { GuidedReview } from "./request-fit.ts";
import { trainingRate, validTrainingCaps } from "./training-pricing.ts";
import type { CapacityBlock, ManagedCatalog } from "./types.ts";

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

const money = (x: unknown): x is string =>
    typeof x === "string" && /^\d{1,16}(?:\.\d{1,6})?$/.test(x);

export function checkedGap(
    check: Extract<CapacityBlock, { required_usd: string }>,
    affected: bigint,
) {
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
    if (
        required < affected ||
        gap <= 0n ||
        (available > 0n && excess > 0n) ||
        required - available + excess !== gap
    )
        return;
    return gap;
}

/** An omitted field is an older operator. A failed or inconsistent check needs review. */
export function monthlyBlocks(
    catalog: Pick<
        ManagedCatalog,
        "minimum_text_compute_usd" | "minimum_text_budget_blocks"
    > | null,
) {
    const checks = catalog?.minimum_text_budget_blocks;
    if (checks === undefined) return [];
    const minimum = catalog?.minimum_text_compute_usd;
    if (!money(minimum) || !Array.isArray(checks) || checks.length > 2)
        return null;
    const seen = new Set<string>();
    for (const check of checks) {
        if (
            !check ||
            !["workspace", "project"].includes(check.reason) ||
            seen.has(check.reason) ||
            !money(check.over_limit_usd) ||
            !checkedGap(check, managedMicros(minimum))
        )
            return null;
        seen.add(check.reason);
    }
    return checks;
}

/** Recompute the cheapest approved single-instance alternative before showing it. */
export function pinnedMinimum(catalog: ManagedCatalog | null) {
    const offer = catalog?.pinned_text_minimum;
    const rate = catalog?.compute_rate;
    const cleanup = rate?.cleanup_seconds;
    if (
        !offer ||
        !rate ||
        catalog?.execution !== "aws-sagemaker" ||
        !rate.gpu_rates?.pinned_training_hourly_usd ||
        !validTrainingCaps(rate) ||
        !money(rate.run_overhead_usd) ||
        !money(catalog.minimum_text_compute_usd) ||
        !money(offer.minimum_text_compute_usd) ||
        !Number.isSafeInteger(cleanup) ||
        cleanup === undefined ||
        cleanup < 1800 ||
        cleanup > 3600
    )
        return;
    let best = "";
    let hourly = rate.hourly_usd;
    for (const name of rate.instance_types ?? []) {
        const cap = trainingRate(rate, name);
        if (managedMicros(cap) < managedMicros(hourly)) {
            best = name;
            hourly = cap;
        }
    }
    const cost =
        managedMicros(
            managedCost(hourly, cleanup + 60, rate.run_overhead_usd),
        ) + managedMicros(managedCost(hourly, cleanup + 60));
    if (
        best &&
        best === offer.instance_type &&
        cost === managedMicros(offer.minimum_text_compute_usd) &&
        cost < managedMicros(catalog.minimum_text_compute_usd)
    )
        return offer;
}

/** Only offer a time change for the same text job and the same approved hardware. */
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
    const hourly = trainingRate(rate, before.instance_type);
    const secs = timing.stage_limit_seconds;
    const limits = plan.limits_usd;
    if (
        !limits ||
        ![
            hourly,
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
            managedCost(hourly, seconds + cleanup, rate.run_overhead_usd),
        ) + managedMicros(managedCost(hourly, seconds + cleanup));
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
        const affected = compute + (check.reason === "compute" ? 0n : requests);
        const gap = checkedGap(check, affected);
        if (gap === undefined) return;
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
