import type { ManagedComputeRate } from "./types.ts";

type Limit = number | "unavailable" | "access_denied";
interface Row {
    instance_type: string;
    training: Limit;
    serving: Limit;
}
export interface GPUQuotas {
    region: string;
    instances: Row[];
}

function limit(value: unknown): value is Limit {
    return (
        value === "unavailable" ||
        value === "access_denied" ||
        (typeof value === "number" &&
            Number.isInteger(value) &&
            value >= 0 &&
            value <= 2147483647)
    );
}

function row(item: unknown, expected: string): item is Row {
    return (
        !!item &&
        typeof item === "object" &&
        "instance_type" in item &&
        item.instance_type === expected &&
        /^ml\.(?:g[56]\.[24]?|g[67]e\.(?:[248]|12)|p5\.4)xlarge$/.test(
            expected,
        ) &&
        "training" in item &&
        limit(item.training) &&
        "serving" in item &&
        limit(item.serving)
    );
}

export function readQuotas(
    value: unknown,
    rate?: ManagedComputeRate,
): GPUQuotas {
    const expected = rate?.instance_types;
    const region = rate?.gpu_rates?.region;
    if (
        !value ||
        typeof value !== "object" ||
        !("region" in value) ||
        typeof value.region !== "string" ||
        !/^[a-z]{2}-[a-z]+-[0-9]$/.test(value.region) ||
        (region && region !== value.region) ||
        !expected?.length ||
        expected.length > 5 ||
        new Set(expected).size !== expected.length ||
        !("instances" in value) ||
        !Array.isArray(value.instances) ||
        value.instances.length !== expected.length ||
        !value.instances.every((item, i) => row(item, expected[i]))
    )
        throw new Error("Check the GPU quotas on the current profile.");
    return { region: value.region, instances: value.instances };
}

export function quotaLabel(value: Limit) {
    if (value === "unavailable") return "Unknown";
    if (value === "access_denied") return "No access";
    return String(value);
}
