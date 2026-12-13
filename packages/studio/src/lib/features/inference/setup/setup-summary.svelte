<!--
    @component
    The reviewed choices of an endpoint setup: destination, model, authentication,
    network, processing regions, limits, tools, data permission, trace capture, budget
    and token prices.
-->
<script lang="ts">
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import type { InferenceBudget } from "../types.ts";
    import { setupSummary } from "./summary.ts";
    import type { SetupConfig } from "./types.ts";

    interface Props {
        config: SetupConfig;
        budget?: InferenceBudget | null;
    }

    let { config, budget = null }: Props = $props();

    const summary = $derived(setupSummary(config, budget));
</script>

<div class="flex flex-col gap-3">
    <KeyValues entries={summary.rows} />
    <div class="flex flex-col gap-1 rounded-md border p-3 text-sm">
        <span class="text-xs font-medium text-muted-foreground">
            Trace capture
        </span>
        <p>{summary.capture}</p>
        {#if summary.permission}
            <small class="text-xs text-muted-foreground">
                {summary.permission}
            </small>
        {/if}
    </div>
    <p class="text-xs text-muted-foreground">{summary.budgetNote}</p>
    <p class="text-xs text-muted-foreground">{summary.pricingNote}</p>
</div>
