<script lang="ts">
    import { Input } from "#lib/components/ui/input/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import {
        limitForBalance,
        type Policy,
        type Preview,
        type Summary,
        microDecimal,
    } from "./budget.ts";

    let {
        period,
        policy,
        profile,
        close,
    }: {
        period?: Preview;
        policy: Policy;
        profile?: Summary["compute_profile"];
        close: (limit?: string) => void;
    } = $props();
    let target = $state("");
    const result = $derived(
        period && target
            ? limitForBalance(period, policy, target, profile)
            : undefined,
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
        The limit covers spending, holds and storage. It repeats each month.
    </p>
    <div aria-live="polite" class="[overflow-wrap:anywhere] tabular-nums">
        {#if result?.error}
            <p class="text-destructive">{result.error}</p>
        {:else if result?.limit && result.committed !== undefined}
            {budgetMoney(Number(result.committed) / 1000000)} committed +
            {budgetMoney(target)} for the workspace
            {#if !profile}
                <p class="mt-2">
                    Compute allowance unverified. Ask your operator before a
                    run.
                </p>
            {:else if result.computeGap > 0n}
                <p class="mt-2">
                    Compute for {profile.project} is {budgetMoney(
                        microDecimal(result.computeGap),
                    )} short. Ask your operator to review the allowance.
                </p>
            {/if}
            {#if result.projectGaps.length}
                <div class="mt-2">
                    {#each result.projectGaps as gap (gap.project)}
                        <p>
                            Project {gap.project} is {budgetMoney(
                                microDecimal(gap.short),
                            )} short.
                        </p>
                    {/each}
                    <p class="text-xs text-muted-foreground">
                        Review project limits below. Each limit applies
                        separately.
                    </p>
                </div>
            {:else if policy.projects.length && !period?.project_usage}
                <p class="mt-2">
                    Project balances are unavailable for this period.
                </p>
            {/if}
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
