import type { ManagedCatalog, SessionCosts } from "./types.ts";
import { acceleratorLabel, sameGpuRates } from "./gpu.ts";
import { managedCost, managedMicros } from "./managed.ts";

/** Undefined for unpriced sessions, false for a stale or inconsistent review. */
export function sessionPrices(
    catalog: ManagedCatalog | null,
    quote: SessionCosts,
): SessionCosts["session_pricing"] | false {
    if (!sameGpuRates(catalog, quote.gpu_rates)) return false;
    const terms = quote.session_pricing;
    const rate = catalog?.compute_rate;
    // Without an approved rate, the compute hold is the only figure we can show.
    if (terms === undefined && !quote.gpu_rates) return undefined;
    const cleanup = quote.cleanup_seconds;
    if (
        !rate ||
        cleanup === undefined ||
        !Number.isSafeInteger(cleanup) ||
        cleanup < 0 ||
        cleanup !== rate.cleanup_seconds ||
        quote.hourly_usd !== rate.hourly_usd ||
        typeof rate.run_overhead_usd !== "string"
    )
        return false;
    const prices = quote.gpu_rates?.serving;
    if (
        catalog?.execution === "aws-sagemaker"
            ? !prices
            : catalog?.execution !== "kubernetes" ||
              prices ||
              quote.instance_type ||
              quote.l4_only
    )
        return false;

    const window = quote.serving_seconds + cleanup;
    const cost = (hourly: string) =>
        managedCost(hourly, window, rate.run_overhead_usd);
    try {
        if (cost(rate.hourly_usd) !== quote.max_serving_usd) return false;
        const eligible = prices
            ? (rate.instance_types ?? [])
                  .filter(
                      (name) =>
                          (!quote.instance_type ||
                              quote.instance_type === name) &&
                          (!quote.l4_only || acceleratorLabel(name) === "L4"),
                  )
                  .sort((a, b) => Number(prices[a]) - Number(prices[b]))
            : [undefined];
        if (!eligible.length) return false;
        const options = eligible.map((name) => {
            const hourly = prices && name ? prices[name] : rate.hourly_usd;
            return {
                instance_type: name,
                hourly_usd: hourly,
                full_session_usd: cost(hourly),
            };
        });
        // Older operators supplied the rate sheet without the calculated totals.
        if (
            terms !== undefined &&
            (!terms ||
                !Array.isArray(terms.options) ||
                terms.overhead_usd !== rate.run_overhead_usd ||
                terms.options.length !== options.length ||
                options.some((item, i) => {
                    const row = terms.options[i];
                    return (
                        !row ||
                        row.instance_type !== item.instance_type ||
                        row.hourly_usd !== item.hourly_usd ||
                        row.full_session_usd !== item.full_session_usd
                    );
                }))
        )
            return false;
        if (
            options.some(
                ({ hourly_usd }) =>
                    managedMicros(hourly_usd) <= 0n ||
                    managedMicros(hourly_usd) > managedMicros(rate.hourly_usd),
            )
        )
            return false;
        return { options, overhead_usd: rate.run_overhead_usd };
    } catch {
        return false;
    }
}
