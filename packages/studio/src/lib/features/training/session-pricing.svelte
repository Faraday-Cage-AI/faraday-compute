<script lang="ts">
    import {
        managedMoney,
        sessionDuration,
        refreshComputeProfile,
    } from "./managed.ts";
    import { acceleratorLabel } from "./gpu.ts";
    import type { SessionCosts } from "./types.ts";

    import { sessionPrices } from "./session-pricing.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { Button } from "#lib/components/ui/button/index.js";

    let {
        quote,
        expired = "",
        recheck,
    }: {
        quote: SessionCosts;
        expired?: string;
        recheck: () => void;
    } = $props();
    const studio = useStudio();
    const terms = $derived(sessionPrices(studio.managed.catalog, quote));
    let busy = $state(false);
    let error = $state("");

    async function refresh() {
        if (busy) return;
        busy = true;
        error = "";
        const current = quote;
        try {
            if ((await refreshComputeProfile(studio)) && current === quote)
                recheck();
        } catch {
            error =
                "Couldn’t confirm prices. Refresh the workspace and reopen this model.";
        } finally {
            busy = false;
        }
    }
</script>

{#if expired || terms === false}
    <div class="grid justify-items-start gap-2 text-sm">
        <p role="alert">
            {error ||
                expired ||
                "GPU prices changed. Check the new estimate before starting."}
        </p>
        <Button
            size="sm"
            type="button"
            variant="outline"
            disabled={busy}
            onclick={refresh}
        >
            {busy ? "Checking prices…" : "Refresh prices"}
        </Button>
    </div>
{:else if terms}
    <section
        class="min-w-0 rounded-lg border bg-muted/20 p-3 text-sm"
        aria-label="Session cost estimate"
    >
        <div class="flex flex-wrap items-baseline justify-between gap-x-2">
            <strong>Full session estimate</strong>
            <span class="text-xs text-muted-foreground">Before credits</span>
        </div>
        <dl class="my-2 grid gap-2">
            {#each terms.options as option (option.instance_type)}
                <div
                    class="flex flex-wrap items-baseline justify-between gap-x-3"
                >
                    <dt class="break-all">
                        {#if option.instance_type}
                            {acceleratorLabel(option.instance_type)}
                            <span class="text-xs text-muted-foreground">
                                {option.instance_type}
                            </span>
                        {:else}Cluster pool{/if}
                    </dt>
                    <dd class="tabular-nums">
                        <span class="text-xs text-muted-foreground">
                            {managedMoney(option.hourly_usd)}/h
                        </span>
                        <strong class="ml-1">
                            {managedMoney(option.full_session_usd)}
                        </strong>
                    </dd>
                </div>
            {/each}
        </dl>
        <p class="text-xs text-muted-foreground">
            {[
                sessionDuration(quote.serving_seconds) + " limit",
                quote.cleanup_seconds &&
                    sessionDuration(quote.cleanup_seconds) + " cleanup",
                Number(terms.overhead_usd) &&
                    managedMoney(terms.overhead_usd) + " overhead",
            ]
                .filter(Boolean)
                .join(" + ")}.
            {#if terms.options.length > 1}Lowest rate first, subject to
                availability.{/if}
            {#if quote.gpu_rates?.reviewed_on}Rates reviewed {quote.gpu_rates
                    .reviewed_on}.{/if}
        </p>
    </section>
{/if}
