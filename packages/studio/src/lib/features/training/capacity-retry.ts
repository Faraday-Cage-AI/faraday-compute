import { managedMicros } from "./managed.ts";
import type { ManagedWorkflow } from "./types.ts";

export interface CapacityRetry {
    max_serving_usd: string;
    workflow: ManagedWorkflow;
}

/** Only the budget may change between the two choices presented for one approval. */
export function checkedRetry(
    base: ManagedWorkflow | undefined,
    offer: CapacityRetry | undefined,
    requests: unknown,
) {
    const plan = offer?.workflow;
    if (
        !base ||
        !offer ||
        !plan ||
        !plan.stages ||
        !plan.limits_usd ||
        (base.raw_order_check &&
            (base.minimum == null || base.metric !== "exact_match")) ||
        base.engine !== "text" ||
        !Number.isSafeInteger(base.serving_requests) ||
        base.serving_requests < 0 ||
        base.serving_requests !== requests ||
        !/^[0-9a-f]{64}$/.test(plan.version_sha256) ||
        plan.version_sha256 === base.version_sha256 ||
        plan.stages.budget === base.stages.budget ||
        !/^\d+\.\d{6}$/.test(offer.max_serving_usd) ||
        plan.limits_usd.capacity_retry !== offer.max_serving_usd
    )
        return;
    // Compare against the original shape. No changed test, rate, request count or GPU.
    const common = (value: ManagedWorkflow) => ({
        ...value,
        version_sha256: undefined,
        stages: { ...value.stages, budget: undefined },
        limits_usd: {
            ...value.limits_usd,
            combined: undefined,
            capacity_retry: undefined,
        },
    });
    if (JSON.stringify(common(base)) !== JSON.stringify(common(plan))) return;
    try {
        const cost = managedMicros(offer.max_serving_usd);
        if (
            cost > 0n &&
            managedMicros(base.limits_usd.combined) + cost ===
                managedMicros(plan.limits_usd.combined)
        )
            return offer;
    } catch {
        // An invalid optional quote cannot change the normal launch.
        return;
    }
}
