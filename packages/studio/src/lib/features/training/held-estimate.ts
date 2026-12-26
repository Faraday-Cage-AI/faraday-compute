import { creationTime } from "#lib/features/models/identity.ts";
import {
    managedActive,
    managedMicros,
    managedMoney,
    managedRunTitle,
} from "./managed.ts";
import type { ManagedComputeHolds, ManagedRun } from "./types.ts";

function micros(amount: string | null | undefined): bigint | null {
    return typeof amount === "string" && /^\d+(\.\d{1,6})?$/.test(amount)
        ? managedMicros(amount)
        : null;
}

type Hold = ManagedComputeHolds["finished"]["items"][number];

/** A receipt can change between the catalog and history reads. Only identify
 * stages when the open charges on the receipt still match the reservation. */
function heldStages(row: Hold, run: ManagedRun | undefined) {
    if (!run || managedActive(run)) return null;
    const held = { training: 0n, serving: 0n };
    const seen = new Set<string>();
    for (const charge of run.compute ?? []) {
        const stage = charge.stage;
        if ((stage !== "training" && stage !== "serving") || seen.has(stage))
            return null;
        seen.add(stage);
        const amount = micros(charge.held_usd);
        if (amount === null || (amount && charge.recorded_charge_usd != null))
            return null;
        held[stage] = amount;
    }
    const sum = held.training + held.serving;
    return sum && sum === micros(row.held_usd) ? held : null;
}

function receiptFor(row: Hold, runs: ManagedRun[]) {
    if (row.operator === "go") return undefined;
    const matches = runs.filter((run) => run.id === row.run_id);
    return matches.length === 1 ? matches[0] : undefined;
}

/** Allow opening an older receipt even when it's outside the first page of history. */
export function heldReceipts(items: Hold[], runs: ManagedRun[]) {
    const rows = items.map((row, index) => {
        const run = receiptFor(row, runs);
        const stages = heldStages(row, run);
        const name = run ? managedRunTitle(run) : `Run ${index + 1}`;
        const time = creationTime(run?.created_at);
        const stage = !stages
            ? ""
            : stages.training && stages.serving
              ? "Training and serving"
              : stages.training
                ? "Training"
                : "Serving";
        return {
            run: run ?? { id: row.run_id },
            operator: row.operator,
            name,
            time,
            stage,
            amount: managedMoney(row.held_usd),
        };
    });
    return rows.map((row, index) => {
        const duplicate = rows.some(
            (other) =>
                other !== row &&
                other.name === row.name &&
                other.time === row.time,
        );
        return {
            ...row,
            detail: [row.stage, row.time, duplicate && `Run ${index + 1}`]
                .filter(Boolean)
                .join(" · "),
        };
    });
}

/**
 * Match the allowance against the independently paged run list. The list spans
 * compute profiles. A partial estimate could make the outstanding cost look lower.
 * Only the catalog determines the available balance.
 */
export function heldEstimate(
    holds: ManagedComputeHolds["finished"] | undefined,
    runs: ManagedRun[],
) {
    if (!holds?.run_count || holds.items.length !== holds.run_count)
        return null;
    const ids = new Set<string>();
    const held = { training: 0n, serving: 0n };
    const usage = { training: 0n, serving: 0n };
    for (const row of holds.items) {
        if (!row.run_id || ids.has(row.run_id)) return null;
        ids.add(row.run_id);
        const run = receiptFor(row, runs);
        const stages = heldStages(row, run);
        if (!run || !stages) return null;
        for (const stage of ["training", "serving"] as const) {
            if (!stages[stage]) continue;
            const estimated = micros(
                run.compute_estimates?.[stage]?.estimated_usd,
            );
            if (estimated === null) return null;
            held[stage] += stages[stage];
            usage[stage] += estimated;
        }
    }
    if (
        held.training !== micros(holds.training_usd) ||
        held.serving !== micros(holds.serving_usd) ||
        held.training + held.serving !== micros(holds.total_usd)
    )
        return null;

    const money = (amount: bigint) => managedMoney(Number(amount) / 1_000_000);
    return {
        total: money(usage.training + usage.serving),
        training: held.training ? money(usage.training) : null,
        serving: held.serving ? money(usage.serving) : null,
    };
}
