import type { ManagedCatalog } from "./types.ts";

export function acceleratorLabel(instance: string) {
    if (instance.startsWith("ml.g6.")) return "L4";
    if (instance.startsWith("ml.g5.")) return "A10G";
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
