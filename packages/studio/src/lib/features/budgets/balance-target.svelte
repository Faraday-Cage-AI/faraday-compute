<script lang="ts">
    import { Input } from "#lib/components/ui/input/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import { limitForBalance, type Policy, type Preview } from "./budget.ts";

    let {
        period,
        policy,
        close,
    }: {
        period?: Preview;
        policy: Policy;
        close: (limit?: string) => void;
    } = $props();
    let target = $state("");
    const result = $derived(
        period && target ? limitForBalance(period, policy, target) : undefined,
    );
</script>

<section
    class="grid min-w-0 gap-3 rounded-lg border bg-muted/30 p-3 text-sm"
    aria-label="Budget calculator"
>
    <label class="grid gap-2 font-medium">
        Desired balance (USD)
        <Input
            inputmode="decimal"
            maxlength={17}
            bind:value={target}
            placeholder="0.00"
        />
    </label>
    <p class="text-xs text-muted-foreground">
        Studio adds recorded spend, holds and storage to this amount. The new
        limit repeats each month. Project and compute limits stay the same.
    </p>
    <div aria-live="polite" class="[overflow-wrap:anywhere] tabular-nums">
        {#if result?.error}
            <p class="text-destructive">{result.error}</p>
        {:else if result?.limit && result.committed !== undefined}
            {budgetMoney(Number(result.committed) / 1000000)} committed +
            {budgetMoney(target)} available
        {/if}
    </div>
    <div class="flex flex-wrap gap-2">
        <Button
            type="button"
            size="sm"
            variant="outline"
            onclick={() => close()}
        >
            Close calculator
        </Button>
        {#if result?.limit}
            <Button
                type="button"
                size="sm"
                onclick={() => close(result?.limit)}
            >
                Use {budgetMoney(result.limit)} limit
            </Button>
        {/if}
    </div>
</section>
