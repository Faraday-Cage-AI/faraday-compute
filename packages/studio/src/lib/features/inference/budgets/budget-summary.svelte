<!--
    @component
    A budget's amounts: available, held and charged, the per-request hold and the requests
    in flight across its endpoints. `review` adds "Review budget".
-->
<script lang="ts">
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceBudget } from "../open.ts";
    import type { InferenceBudget } from "../types.ts";

    let {
        budget,
        review = true,
    }: { budget: InferenceBudget; review?: boolean } = $props();

    const studio = useStudio();
    const status = $derived(
        budget.enabled
            ? budget.can_dispatch
                ? "Available"
                : "At limit"
            : "Paused",
    );
</script>

<section
    aria-label="Inference budget"
    class="flex flex-col gap-3 rounded-lg border p-3 text-sm"
>
    <div class="flex flex-wrap items-start justify-between gap-2">
        <div class="flex flex-col gap-1">
            <span class="text-xs text-muted-foreground">
                {budget.config.project} · {budget.config.name}
            </span>
            <h3 class="flex flex-wrap items-center gap-2 font-medium">
                Inference budget
                <Badge variant={budget.can_dispatch ? "success" : "warning"}>
                    {status}
                </Badge>
            </h3>
        </div>
        {#if review}
            <Button
                variant="link"
                size="sm"
                class="h-auto px-0"
                onclick={() => openInferenceBudget(studio, budget.config.name)}
            >
                Review budget
            </Button>
        {/if}
    </div>
    <div class="grid gap-3 sm:grid-cols-3">
        <div class="flex flex-col gap-0.5">
            <span class="text-xs text-muted-foreground">Available</span>
            <strong class="text-base">
                {budgetMoney(budget.available_usd)}
            </strong>
            <small class="text-xs text-muted-foreground">
                of {budgetMoney(budget.config.max_usd)} lifetime allowance
            </small>
        </div>
        <div class="flex flex-col gap-0.5">
            <span class="text-xs text-muted-foreground">Held for requests</span>
            <strong class="text-base">{budgetMoney(budget.held_usd)}</strong>
            <small class="text-xs text-muted-foreground">
                Released only when charges are reconciled
            </small>
        </div>
        <div class="flex flex-col gap-0.5">
            <span class="text-xs text-muted-foreground">Recorded charges</span>
            <strong class="text-base">
                {budgetMoney(budget.recorded_charges_usd)}
            </strong>
            <small class="text-xs text-muted-foreground">
                Recorded by your operator
            </small>
        </div>
    </div>
    <div
        class="flex flex-wrap justify-between gap-2 text-xs text-muted-foreground"
    >
        <span>
            {budgetMoney(budget.config.reserve_per_request_usd)} held per request
            · {budget.pending}/{budget.config.max_concurrency} in flight across endpoints
        </span>
        {#if Number(budget.over_limit_usd) > 0}
            <strong class="text-destructive">
                {budgetMoney(budget.over_limit_usd)} over allowance
            </strong>
        {/if}
    </div>
</section>
