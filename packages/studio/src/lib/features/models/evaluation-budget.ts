import { managedCost, managedMicros } from "#lib/features/training/managed.ts";
import { checkedGap } from "#lib/features/training/stage-budget.ts";
import type {
    CapacityBlock,
    ManagedCatalog,
    SessionCosts,
} from "#lib/features/training/types.ts";

interface Window {
    minimum_seconds: number;
    minimum_hold_usd: string;
    minimum_shortfall_usd: string;
    serving_seconds?: number;
    max_serving_usd?: string;
}

export type EvaluationReview =
    | { action?: never; quote_sha256: string }
    | {
          action: "blocked";
          reserved: false;
          launch_blocked: CapacityBlock;
          launch_blockers: CapacityBlock[];
          evaluation_floor_seconds: number;
          evaluation_budget?: Window;
          total_hold_usd: string;
          inference_hold_usd: string;
      };

type Blocked = SessionCosts & Extract<EvaluationReview, { action: "blocked" }>;

function ceiling(q: Blocked) {
    let amount = managedMicros(q.max_serving_usd);
    const seen = new Set<string>();
    let busy = false;
    for (const block of q.launch_blockers) {
        if (!block || seen.has(block.reason)) return;
        seen.add(block.reason);
        if (block.reason === "active_runs") {
            busy = true;
            continue;
        }
        if (
            block.reason === "model_files" ||
            block.required_usd !== q.max_serving_usd
        )
            return;
        const gap = checkedGap(block, managedMicros(q.max_serving_usd));
        if (!gap) return;
        const limit = managedMicros(q.max_serving_usd) - gap;
        if (limit < amount) amount = limit;
    }
    return busy ? null : amount;
}

/** Never offer a start token alongside a rejected check. */
export function validReview(q: SessionCosts & EvaluationReview) {
    if (q.action !== "blocked") {
        return (
            q.action === undefined &&
            !(
                "launch_blocked" in q ||
                "launch_blockers" in q ||
                "evaluation_budget" in q
            ) &&
            typeof q.quote_sha256 === "string" &&
            /^[a-f0-9]{64}$/.test(q.quote_sha256)
        );
    }
    return (
        q.reserved === false &&
        !("quote_sha256" in q) &&
        q.inference_hold_usd === "0.000000" &&
        q.total_hold_usd === q.max_serving_usd &&
        Array.isArray(q.launch_blockers) &&
        q.launch_blockers.length > 0 &&
        q.launch_blocked?.reason === q.launch_blockers[0]?.reason &&
        ceiling(q) !== undefined
    );
}

/** Only suggest a time that fits every limit, including cleanup and the full GPU ceiling. */
export function shorterEvaluation(q: Blocked, catalog: ManagedCatalog | null) {
    const offer = q.evaluation_budget;
    const rate = catalog?.compute_rate;
    const minimum = q.evaluation_floor_seconds;
    const limit = ceiling(q);
    const cleanup = rate?.cleanup_seconds;
    if (
        !offer ||
        !rate ||
        limit == null ||
        rate.hourly_usd !== q.hourly_usd ||
        cleanup === undefined ||
        cleanup !== q.cleanup_seconds ||
        rate.run_overhead_usd === undefined ||
        !Number.isSafeInteger(minimum) ||
        minimum < 60 ||
        minimum > q.serving_seconds ||
        minimum !== offer.minimum_seconds
    )
        return;
    const cost = (seconds: number) =>
        managedCost(rate.hourly_usd, seconds + cleanup, rate.run_overhead_usd);
    try {
        if (
            cost(q.serving_seconds) !== q.max_serving_usd ||
            cost(minimum) !== offer.minimum_hold_usd
        )
            return;
        const gap = managedMicros(offer.minimum_hold_usd) - limit;
        if (gap > 0n)
            return offer.serving_seconds === undefined &&
                offer.max_serving_usd === undefined &&
                managedMicros(offer.minimum_shortfall_usd) === gap
                ? offer
                : undefined;
        const seconds = offer.serving_seconds;
        if (
            seconds === undefined ||
            !Number.isSafeInteger(seconds) ||
            seconds < minimum ||
            seconds >= q.serving_seconds ||
            offer.minimum_shortfall_usd !== "0.000000" ||
            cost(seconds) !== offer.max_serving_usd ||
            managedMicros(cost(seconds)) > limit ||
            managedMicros(cost(seconds + 1)) <= limit
        )
            return;
        return offer;
    } catch {
        return;
    }
}
