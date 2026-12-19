import { managedActive, managedMicros, managedMoney } from "./managed.ts";
import type { ManagedComputeHolds, ManagedRun } from "./types.ts";

function micros(amount: string | null | undefined): bigint | null {
    return typeof amount === "string" && /^\d+(\.\d{1,6})?$/.test(amount)
        ? managedMicros(amount)
        : null;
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
        const matches = runs.filter((run) => run.id === row.run_id);
        const run = matches[0];
        if (matches.length !== 1 || managedActive(run)) return null;
        let sum = 0n;
        const stages = new Set<string>();
        for (const charge of run.compute ?? []) {
            const stage = charge.stage;
            if (
                (stage !== "training" && stage !== "serving") ||
                stages.has(stage)
            )
                return null;
            stages.add(stage);
            const amount = micros(charge.held_usd);
            if (amount === null) return null;
            if (!amount) continue;
            const estimated = micros(
                run.compute_estimates?.[stage]?.estimated_usd,
            );
            if (estimated === null || charge.recorded_charge_usd != null)
                return null;
            sum += amount;
            held[stage] += amount;
            usage[stage] += estimated;
        }
        if (!sum || sum !== micros(row.held_usd)) return null;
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
