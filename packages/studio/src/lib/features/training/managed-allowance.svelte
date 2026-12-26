<!--
    @component
    What the tenant may still spend: compute, inference requests and active runs, and
    whether only synthetic data is allowed. Renders nothing when the catalog reports no
    allowance.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { heldEstimate, heldReceipts } from "./held-estimate.ts";
    import { openManagedRun } from "./open.ts";
    import { managedAllowance, managedMoney } from "./managed.ts";
    import type { ManagedCatalog } from "./types.ts";

    interface Props {
        catalog: ManagedCatalog | null;
        showRuns?: boolean;
        review?: boolean;
    }

    let { catalog, showRuns = false, review = false }: Props = $props();
    const studio = useStudio();
    const cost = $derived(catalog?.compute_allowance);
    const breakdown = $derived(catalog?.compute_holds);
    const holds = $derived(breakdown?.finished);

    const receipts = $derived(
        showRuns && holds
            ? heldReceipts(holds.items, studio.managed.items)
            : [],
    );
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
        <details
            open={review}
            class="max-w-xl text-xs"
            aria-label="Compute budget"
        >
            <summary
                class="w-fit cursor-pointer rounded-sm py-1.5 font-medium text-foreground focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            >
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
                    <ul aria-label="Outstanding receipts" class="mt-1 divide-y">
                        {#each receipts as row (row.run.id)}
                            <li>
                                {#if row.operator === "go"}
                                    <div
                                        class="flex flex-wrap justify-between gap-2 px-1 py-2"
                                    >
                                        <span>
                                            Training · {short(row.run.id)}
                                        </span>
                                        <span>{row.amount} held</span>
                                    </div>
                                    <p
                                        class="px-1 pb-2 text-xs text-muted-foreground"
                                    >
                                        Review in the Go operator
                                    </p>
                                {:else}
                                    <Button
                                        variant="ghost"
                                        type="button"
                                        class="h-auto min-h-11 w-full justify-between gap-2 px-1 py-2 text-left whitespace-normal"
                                        onclick={() =>
                                            openManagedRun(
                                                studio,
                                                row.run,
                                                "charges",
                                            )}
                                    >
                                        <span class="min-w-0 flex-1">
                                            <span class="sr-only">
                                                View receipt for
                                            </span>
                                            <span class="block truncate">
                                                {row.name}
                                            </span>
                                            {#if row.detail}
                                                <span
                                                    class="block text-xs font-normal text-muted-foreground"
                                                >
                                                    {row.detail}
                                                </span>
                                            {/if}
                                        </span>
                                        <span class="shrink-0 tabular-nums">
                                            {row.amount}<span class="sr-only">
                                                held
                                            </span>
                                        </span>
                                        <ChevronRightIcon
                                            aria-hidden="true"
                                            class="text-muted-foreground"
                                        />
                                    </Button>
                                {/if}
                            </li>
                        {/each}
                    </ul>
                {/if}
            {/if}
        </details>
    {/if}
{/if}
