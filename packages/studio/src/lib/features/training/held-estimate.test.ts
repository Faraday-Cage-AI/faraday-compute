import { expect, it } from "vitest";
import { heldEstimate, heldReceipts } from "./held-estimate.ts";
import type { ManagedRun } from "./types.ts";

const holds = {
    training_usd: "1.200000",
    serving_usd: "2.46",
    total_usd: "3.660000",
    run_count: 2,
    items: [
        { run_id: "one", held_usd: "2.43" },
        { run_id: "two", held_usd: "1.23" },
    ],
};

function receipts(): ManagedRun[] {
    return [
        {
            id: "one",
            phase: "failed",
            compute: [
                { stage: "training", held_usd: "1.20" },
                { stage: "serving", held_usd: "1.23" },
            ],
            compute_estimates: {
                training: { estimated_usd: "0.099999" },
                serving: { estimated_usd: "0.000001" },
            },
        },
        {
            id: "two",
            phase: "stopped",
            compute: [
                { stage: "training", held_usd: "0", recorded_charge_usd: "7" },
                { stage: "serving", held_usd: "1.23" },
            ],
            compute_estimates: {
                training: { estimated_usd: "8" },
                serving: { estimated_usd: "0.2" },
            },
        },
    ];
}

it("adds only the held stages, regardless of list order or other profiles", () => {
    const runs = receipts();
    expect(
        heldEstimate(holds, [
            { ...runs[0], id: "elsewhere" },
            ...runs.reverse(),
        ]),
    ).toEqual({
        total: "$0.3",
        training: "$0.099999",
        serving: "$0.200001",
    });
});

it("distinguishes a zero estimate from a missing estimate or stage", () => {
    const run = receipts()[1];
    const serving = {
        ...holds,
        items: holds.items.slice(1),
        run_count: 1,
        training_usd: "0",
        serving_usd: "1.23",
        total_usd: "1.23",
    };
    run.compute_estimates = { serving: { estimated_usd: "0.000000" } };
    expect(heldEstimate(serving, [run])).toEqual({
        total: "$0",
        training: null,
        serving: "$0",
    });
    run.compute_estimates = {};
    expect(heldEstimate(serving, [run])).toBeNull();
});

it("withholds totals for partial, duplicated or out-of-date receipts", () => {
    const runs = receipts();
    expect(heldEstimate(undefined, runs)).toBeNull();
    expect(heldEstimate({ ...holds, run_count: 3 }, runs)).toBeNull();
    expect(heldEstimate(holds, runs.slice(1))).toBeNull();
    expect(heldEstimate(holds, [...runs, runs[1]])).toBeNull();
    expect(
        heldEstimate(
            { ...holds, items: [holds.items[0], holds.items[0]] },
            runs,
        ),
    ).toBeNull();
    expect(heldEstimate({ ...holds, total_usd: "3.660001" }, runs)).toBeNull();
    expect(
        heldEstimate(
            { ...holds, training_usd: "0", serving_usd: "3.66" },
            runs,
        ),
    ).toBeNull();
    expect(
        heldEstimate(
            {
                ...holds,
                items: holds.items.map((row) => ({ ...row, held_usd: "1.83" })),
            },
            runs,
        ),
    ).toBeNull();
    for (const phase of ["serving", "unknown", undefined]) {
        expect(
            heldEstimate(holds, [runs[0], { ...runs[1], phase }]),
        ).toBeNull();
    }
});

it("rejects ambiguous stages and invalid amounts without breaking the budget", () => {
    const runs = receipts();
    const run = runs[0];
    const charges = run.compute!;
    run.compute = [...charges, { stage: "training", held_usd: "0" }];
    expect(heldEstimate(holds, runs)).toBeNull();
    run.compute = [...charges, { stage: "other", held_usd: "0" }];
    expect(heldEstimate(holds, runs)).toBeNull();
    run.compute = charges;
    charges[0].recorded_charge_usd = "0";
    expect(heldEstimate(holds, runs)).toBeNull();
    charges[0].recorded_charge_usd = null;
    for (const bad of [null, "", "-1", "0.11.1", "0.1234567", "NaN", "1e5"]) {
        run.compute_estimates = {
            ...run.compute_estimates,
            training: { estimated_usd: bad },
        };
        expect(heldEstimate(holds, runs)).toBeNull();
    }
});

it("shows only verified stages, keeping a link to each missing or stale receipt", () => {
    const runs = receipts();
    const stages = (items: ManagedRun[]) =>
        heldReceipts(holds.items, items).map((row) => [row.run.id, row.stage]);
    expect(stages(runs)).toEqual([
        ["one", "Training and serving"],
        ["two", "Serving"],
    ]);
    runs[0].compute![0].held_usd = "0.10";
    expect(stages(runs.slice(0, 1))).toEqual([
        ["one", ""],
        ["two", ""],
    ]);
    expect(stages([...runs, runs[1]])).toEqual([
        ["one", ""],
        ["two", ""],
    ]);
});
