<!--
    @component
    What the tenant may still spend: compute, inference requests and active runs, and
    whether only synthetic data is allowed. Renders nothing when the catalog reports no
    allowance.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { heldEstimate } from "./held-estimate.ts";
    import { openManagedRun } from "./open.ts";
    import { managedAllowance, managedMoney } from "./managed.ts";
    import type { ManagedCatalog } from "./types.ts";

    interface Props {
        catalog: ManagedCatalog | null;
        showRuns?: boolean;
    }

    let { catalog, showRuns = false }: Props = $props();
    const studio = useStudio();
    const cost = $derived(catalog?.compute_allowance);
    const breakdown = $derived(catalog?.compute_holds);
    const holds = $derived(breakdown?.finished);

    const estimate = $derived(heldEstimate(holds, studio.managed.items));
    const allowance = $derived(managedAllowance(catalog));
</script>

{#if allowance}
    <dl
        aria-label="Allowance"
        class="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"
    >
        <div class="flex gap-1">
            <dt>Compute</dt>
            <dd class="font-medium text-foreground">{allowance.compute}</dd>
        </div>
        <div class="flex gap-1">
            <dt>Inference</dt>
            <dd class="font-medium text-foreground">{allowance.inference}</dd>
        </div>
        <div class="flex gap-1">
            <dt>Active runs</dt>
            <dd class="font-medium text-foreground">{allowance.activeRuns}</dd>
        </div>
        {#if allowance.syntheticOnly}
            <div><dt>Synthetic data only</dt></div>
        {/if}
    </dl>
    {#if cost && breakdown && holds && (holds.run_count || Number(breakdown.active_usd) > 0 || Number(cost.recorded_charges_usd) > 0)}
        <details class="max-w-xl text-xs" aria-label="Compute budget">
            <summary class="cursor-pointer py-1 font-medium text-foreground">
                {#if holds.run_count}
                    {managedMoney(holds.total_usd)} held for {holds.run_count} finished
                    {holds.run_count === 1 ? "run" : "runs"}
                {:else}
                    View compute budget
                {/if}
            </summary>
            <dl
                class="mt-1 grid grid-cols-[1fr_auto] gap-x-3 gap-y-1 text-muted-foreground [&>dd]:text-right [&>dd]:font-medium [&>dd]:text-foreground [&>dd]:tabular-nums"
            >
                <dt>Compute limit</dt>
                <dd>{managedMoney(cost.limit_usd)}</dd>
                <dt>Recorded charges</dt>
                <dd>{managedMoney(cost.recorded_charges_usd)}</dd>
                <dt>Held for active runs</dt>
                <dd>{managedMoney(breakdown.active_usd)}</dd>
                {#if holds.run_count}
                    <dt>Held for finished training</dt>
                    <dd>{managedMoney(holds.training_usd)}</dd>
                    <dt>Held for finished serving</dt>
                    <dd>{managedMoney(holds.serving_usd)}</dd>
                {/if}
                <dt>Available</dt>
                <dd>{managedMoney(cost.available_usd)}</dd>
            </dl>
            {#if holds.run_count}
                {#if estimate}
                    <div class="mt-2 border-t pt-2">
                        <div class="flex justify-between gap-3 font-medium">
                            <span>Estimated GPU cost for these holds</span>
                            <span class="tabular-nums">{estimate.total}</span>
                        </div>
                        <p class="mt-1 text-muted-foreground">
                            {#if estimate.training}Training {estimate.training}{/if}
                            {#if estimate.training && estimate.serving}
                                ·
                            {/if}
                            {#if estimate.serving}Serving {estimate.serving}{/if}
                        </p>
                        <p class="mt-1 leading-relaxed text-muted-foreground">
                            Based on runtime and hourly rates. The final bill
                            may differ.
                        </p>
                    </div>
                {/if}
                <p class="mt-2 leading-relaxed text-muted-foreground">
                    Holds stay in place until an operator verifies cleanup and
                    records the final charges.
                </p>
                {#if showRuns}
                    <p class="mt-2 font-medium">
                        {holds.run_count > holds.items.length
                            ? `Showing ${holds.items.length} of ${holds.run_count} runs`
                            : "Runs with outstanding holds"}
                    </p>
                    <ul class="divide-y">
                        {#each holds.items as row (row.run_id)}
                            <li class="flex items-center justify-between gap-2">
                                <Button
                                    size="sm"
                                    variant="link"
                                    type="button"
                                    class="px-0"
                                    aria-label={`Open run ${row.run_id}`}
                                    onclick={() =>
                                        openManagedRun(studio, {
                                            id: row.run_id,
                                        })}
                                >
                                    {short(row.run_id)}
                                </Button>
                                <span class="tabular-nums">
                                    {managedMoney(row.held_usd)}
                                </span>
                            </li>
                        {/each}
                    </ul>
                {/if}
            {/if}
        </details>
    {/if}
{/if}
