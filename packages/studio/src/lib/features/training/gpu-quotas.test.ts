import { expect, it } from "vitest";
import { acceleratorLabel } from "./gpu.ts";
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

it("recognizes larger single-GPU types without conflating L40S with L4", () => {
    const large = ["ml.g6e.4xlarge", "ml.g7e.8xlarge", "ml.p5.4xlarge"];
    expect(
        read(large).instances.map((r) => acceleratorLabel(r.instance_type)),
    ).toEqual(["L40S", "RTX PRO 6000", "H100"]);
    expect(() => read(["ml.g7e.16xlarge"])).toThrow();
    expect(() => read(["ml.p5.48xlarge"])).toThrow();
});

it("distinguishes the number of physical cards on reviewed serving hosts", () => {
    expect(acceleratorLabel("ml.g5.8xlarge")).toBe("A10G");
    expect(acceleratorLabel("ml.g5.12xlarge")).toBe("4 × A10G");
    expect(acceleratorLabel("ml.g6.12xlarge")).toBe("4 × L4");
    expect(acceleratorLabel("ml.g6e.12xlarge")).toBe("4 × L40S");
});
