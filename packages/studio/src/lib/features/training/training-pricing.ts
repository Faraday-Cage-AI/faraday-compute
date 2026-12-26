import { managedCost, managedMicros } from "./managed.ts";
import type {
    ManagedCatalog,
    ManagedComputeRate,
    ManagedWorkflow,
} from "./types.ts";

interface Option {
    instance_type?: string;
    hourly_usd: string;
    full_stage_usd: string;
}

export interface TrainingPricing {
    training_seconds: number;
    serving_seconds: number;
    cleanup_seconds: number;
    overhead_usd: string;
    training: Option[];
    serving: Option[];
    lowest_compute_usd: string;
    highest_compute_usd: string;
}

export interface TrainingQuote {
    training_pricing?: TrainingPricing;
    workflow?: ManagedWorkflow;
    request?: {
        training_timeout_seconds?: unknown;
        serving_seconds?: unknown;
        instance_type?: unknown;
        recipe?: { method?: unknown };
    };
}

const amount = (value: unknown): value is string =>
    typeof value === "string" && /^\d{1,10}(\.\d{1,6})?$/.test(value);

/** Only explicit ceilings can change a hold. Estimates can be lower. */
export function validTrainingCaps(rate: ManagedComputeRate) {
    const prices = rate.gpu_rates;
    const caps = prices?.pinned_training_hourly_usd;
    if (caps === undefined) return true;
    if (
        !caps ||
        typeof caps !== "object" ||
        Array.isArray(caps) ||
        !Object.keys(caps).length ||
        !amount(rate.hourly_usd)
    )
        return false;
    const pool = managedMicros(rate.hourly_usd);
    return Object.entries(caps).every(([name, value]) => {
        if (!rate.instance_types?.includes(name) || !amount(value))
            return false;
        const cap = managedMicros(value);
        return (
            cap <= pool &&
            [prices?.training?.[name], prices?.serving?.[name]].every(
                (cost) =>
                    amount(cost) &&
                    managedMicros(cost) > 0n &&
                    managedMicros(cost) <= cap,
            )
        );
    });
}

export function trainingRate(rate: ManagedComputeRate, selected: unknown) {
    const caps = rate.gpu_rates?.pinned_training_hourly_usd;
    return typeof selected === "string" &&
        caps &&
        Object.hasOwn(caps, selected) &&
        validTrainingCaps(rate)
        ? caps[selected]
        : rate.hourly_usd;
}

/** Recalculate both stages independently from the reviewed catalog, in placement order. */
export function matchesTrainingEstimate(
    catalog: ManagedCatalog | null | undefined,
    quote: TrainingQuote,
): boolean {
    const p = quote.training_pricing;
    // Older operators and AWS accounts without an approved rate sheet show holds only.
    const rate = catalog?.compute_rate;
    const caps = rate?.gpu_rates?.pinned_training_hourly_usd;
    if (rate && !validTrainingCaps(rate)) return false;
    if (p === undefined) return caps === undefined;
    const { request, workflow } = quote;
    const reward = request?.recipe?.method === "reward";
    if (
        !p ||
        !request ||
        !rate ||
        !workflow ||
        reward !== (workflow.engine === "reward") ||
        p.training_seconds !== request.training_timeout_seconds ||
        p.serving_seconds !== (reward ? 0 : request.serving_seconds) ||
        !Number.isSafeInteger(p.training_seconds) ||
        p.training_seconds < 1 ||
        !Number.isSafeInteger(p.serving_seconds) ||
        (!reward && p.serving_seconds < 1) ||
        !Number.isSafeInteger(p.cleanup_seconds) ||
        p.cleanup_seconds < 0 ||
        p.cleanup_seconds !== rate.cleanup_seconds ||
        !amount(p.overhead_usd) ||
        p.overhead_usd !== rate.run_overhead_usd ||
        !amount(rate.hourly_usd) ||
        !amount(p.lowest_compute_usd) ||
        !amount(p.highest_compute_usd)
    )
        return false;
    const machines = rate.instance_types ?? [];
    const pin = request.instance_type;
    if (
        catalog?.execution === "aws-sagemaker"
            ? !rate.gpu_rates ||
              !machines.length ||
              new Set(machines).size !== machines.length
            : catalog?.execution !== "kubernetes" ||
              rate.gpu_rates ||
              machines.length ||
              pin ||
              p.cleanup_seconds
    )
        return false;

    let low = 0n;
    let high = 0n;
    for (const stage of ["training", "serving"] as const) {
        const rows = p[stage];
        if (!Array.isArray(rows)) return false;
        const train = stage === "training";
        if (!train && reward) {
            if (rows.length) return false;
            continue;
        }
        const prices = rate.gpu_rates?.[stage];
        const order = prices
            ? machines
                  .filter((name) => pin == null || name === pin)
                  .sort((a, b) => Number(prices[a]) - Number(prices[b]))
            : [undefined];
        if (!order.length || rows.length !== order.length) return false;
        const seconds =
            (train ? p.training_seconds : p.serving_seconds) +
            p.cleanup_seconds;
        const limit = train
            ? workflow.limits_usd?.training
            : workflow.limits_usd?.evaluation_and_serving;
        if (!amount(limit)) return false;
        if (
            caps &&
            managedMicros(limit) <
                managedMicros(
                    managedCost(
                        trainingRate(rate, pin),
                        seconds,
                        train ? p.overhead_usd : "0",
                    ),
                )
        )
            return false;
        for (const [i, name] of order.entries()) {
            const hourly = name && prices ? prices[name] : rate.hourly_usd;
            const row = rows[i];
            if (
                !row ||
                !amount(hourly) ||
                row.instance_type !== name ||
                row.hourly_usd !== hourly ||
                managedMicros(hourly) <= 0n ||
                managedMicros(hourly) > managedMicros(rate.hourly_usd) ||
                row.full_stage_usd !==
                    managedCost(
                        hourly,
                        seconds,
                        train ? p.overhead_usd : "0",
                    ) ||
                managedMicros(row.full_stage_usd) > managedMicros(limit)
            )
                return false;
        }
        low += managedMicros(rows[0].full_stage_usd);
        high += managedMicros(rows[rows.length - 1].full_stage_usd);
    }
    return (
        managedMicros(p.lowest_compute_usd) === low &&
        managedMicros(p.highest_compute_usd) === high
    );
}
