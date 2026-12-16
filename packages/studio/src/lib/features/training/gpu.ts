import type { ManagedCatalog } from "./types.ts";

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
            const gpu = value.startsWith("ml.g6.")
                ? "L4"
                : value.startsWith("ml.g5.")
                  ? "A10G"
                  : "GPU";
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
