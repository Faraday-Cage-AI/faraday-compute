import { expect, it } from "vitest";
import { readQuotas } from "./gpu-quotas.ts";

const sizes = [
    "ml.g6.xlarge",
    "ml.g5.xlarge",
    "ml.g6.2xlarge",
    "ml.g6.4xlarge",
    "ml.g5.4xlarge",
];

function read(instance_types: string[]) {
    const instances = instance_types.map((instance_type) => ({
        instance_type,
        training: 1,
        serving: 0,
    }));
    return readQuotas(
        { region: "us-east-1", instances },
        { instance_types, hourly_usd: "2.03" },
    );
}

it("displays five approved placements including larger A10G and L4 hosts", () => {
    expect(read(sizes).instances.map((item) => item.instance_type)).toEqual(
        sizes,
    );
});

it("rejects oversized lists and unrecognized instance sizes", () => {
    expect(() => read([...sizes, "ml.g5.2xlarge"])).toThrow();
    expect(() => read(["ml.g6.8xlarge"])).toThrow();
});
