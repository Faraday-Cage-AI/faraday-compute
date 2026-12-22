<script lang="ts">
    import type { Readable } from "svelte/store";
    import { Button } from "#lib/components/ui/button/index.js";
    import LaunchBlockers from "./launch-blockers.svelte";
    import { managedMoney } from "./managed.ts";
    import type { BlockedSession } from "./serving.ts";
    import type { ManagedServeQuote } from "./types.ts";
    import SessionPricing from "./session-pricing.svelte";
    import { sameServingOwner } from "./customer-compute.ts";
    import { sessionPrices } from "./session-pricing.ts";
    import { useStudio } from "#lib/state/context.ts";
    const studio = useStudio();

    let {
        reviewed,
        expired,
        recheck,
    }: {
        reviewed: Readable<BlockedSession | ManagedServeQuote | null>;
        expired: Readable<string>;
        recheck: (
            review: BlockedSession | ManagedServeQuote,
            reduce: boolean,
        ) => void;
    } = $props();
</script>

{#if $reviewed && !sameServingOwner(studio.managed.catalog, $reviewed)}
    <p role="alert">Compute account changed. Reopen this model.</p>
{:else if $reviewed}
    {@const snapshot = $reviewed}
    <SessionPricing
        quote={snapshot}
        expired={$expired}
        recheck={() => recheck(snapshot, false)}
    />
    {#if snapshot.action === "blocked" && sessionPrices(studio.managed.catalog, snapshot) !== false}
        {@const review = snapshot}
        {@const fit = review.request_fit}
        <div class="grid min-w-0 gap-2 text-sm">
            <LaunchBlockers
                first={review.launch_blocked}
                checks={review.launch_blockers}
            />
            {#if fit}
                <div class="grid gap-1">
                    <p class="font-medium">
                        Inference requests · {fit.serving_requests} of {review.serving_requests}
                    </p>
                    <p class="text-xs text-muted-foreground">
                        {managedMoney(fit.total_hold_usd)} maximum with the same model
                        and time limits.
                    </p>
                </div>
            {/if}
            <div class="flex flex-wrap items-center gap-2">
                {#if fit}
                    <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        class="h-auto max-w-full py-1.5 whitespace-normal"
                        onclick={() => recheck(review, true)}
                    >
                        Use {fit.serving_requests}
                        {fit.serving_requests === 1 ? "request" : "requests"} and
                        recheck
                    </Button>
                {/if}
                <Button
                    type="button"
                    variant={fit ? "ghost" : "outline"}
                    size="sm"
                    onclick={() => recheck(review, false)}
                >
                    Recheck limits
                </Button>
            </div>
        </div>
    {/if}
{/if}
