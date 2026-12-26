import {
    matchesTrainingEstimate,
    validTrainingCaps,
    type TrainingQuote,
} from "./training-pricing.ts";
import type { ManagedCatalog, ManagedComputeRate } from "./types.ts";

export function acceleratorLabel(instance: string) {
    if (instance === "ml.g5.12xlarge") return "4 × A10G";
    if (instance === "ml.g6.12xlarge") return "4 × L4";
    if (instance === "ml.g6e.12xlarge") return "4 × L40S";
    if (instance === "ml.g7e.12xlarge") return "2 × RTX PRO 6000";
    if (instance.startsWith("ml.g6.")) return "L4";
    if (instance.startsWith("ml.g5.")) return "A10G";
    if (instance.startsWith("ml.g6e.")) return "L40S";
    if (instance.startsWith("ml.g7e.")) return "RTX PRO 6000";
    if (instance === "ml.p5.4xlarge") return "H100";
    return "GPU";
}

/** Display the operator's approved placements, even when per-device prices are unavailable. */
export function gpuOptions(catalog?: ManagedCatalog | null) {
    const rate = catalog?.compute_rate;
    if (catalog?.execution !== "aws-sagemaker" || !rate?.instance_types?.length)
        return [];
    return [
        {
            value: "",
            label: rate.gpu_rates
                ? "Automatic · lowest rate first"
                : "Automatic · workspace order",
        },
        ...rate.instance_types.map((value) => {
            const gpu = acceleratorLabel(value);
            const hourly = rate.gpu_rates?.training[value];
            return {
                value,
                label:
                    gpu +
                    " · " +
                    value +
                    (hourly ? " · $" + hourly + "/h training" : ""),
            };
        }),
    ];
}

/** Prices are reviewed separately from the profile and can change on restart. */
export function quotePricesMatch(
    catalog: ManagedCatalog | null | undefined,
    quote: TrainingQuote & {
        gpu_rates?: ManagedComputeRate["gpu_rates"];
    },
): boolean {
    if (
        (catalog?.compute_rate?.gpu_rates || quote.gpu_rates) &&
        !/^[0-9a-f]{64}$/.test(quote.workflow?.version_sha256 ?? "")
    )
        return false;
    return (
        sameGpuRates(catalog, quote.gpu_rates) &&
        matchesTrainingEstimate(catalog, quote)
    );
}

export function sameGpuRates(
    catalog: ManagedCatalog | null | undefined,
    offered: ManagedComputeRate["gpu_rates"],
): boolean {
    const expected = catalog?.compute_rate?.gpu_rates;
    if (!expected && !offered) return true;
    if (
        !expected ||
        !offered ||
        expected.region !== offered.region ||
        expected.reviewed_on !== offered.reviewed_on
    )
        return false;
    const instances = catalog?.compute_rate?.instance_types ?? [];
    const caps = expected.pinned_training_hourly_usd;
    const other = offered.pinned_training_hourly_usd;
    if (caps !== undefined || other !== undefined) {
        if (
            !caps ||
            !other ||
            !catalog?.compute_rate ||
            !validTrainingCaps(catalog.compute_rate) ||
            Object.keys(caps).length !== Object.keys(other).length ||
            !Object.keys(caps).every((k) => caps[k] === other[k])
        )
            return false;
    }
    return (
        instances.length > 0 &&
        (["training", "serving"] as const).every((stage) => {
            const before = expected[stage];
            const next = offered[stage];
            return (
                before &&
                next &&
                Object.keys(before).length === instances.length &&
                Object.keys(next).length === instances.length &&
                instances.every(
                    (name) =>
                        typeof next[name] === "string" &&
                        before[name] === next[name],
                )
            );
        })
    );
}
