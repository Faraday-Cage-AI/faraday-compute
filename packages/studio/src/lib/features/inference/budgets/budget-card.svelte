<!--
    @component
    An endpoint's budget in the playground settings: available, held and charged amounts,
    with "Review budget" when `review` is set. Without a budget it offers "Set up budget".
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceBudgets } from "../open.ts";
    import type { InferenceEndpoint } from "../types.ts";
    import BudgetSummary from "./budget-summary.svelte";

    let {
        endpoint,
        review = true,
    }: { endpoint: InferenceEndpoint | undefined; review?: boolean } = $props();

    const studio = useStudio();
</script>

{#if endpoint}
    {#if endpoint.budget}
        <BudgetSummary budget={endpoint.budget} {review} />
    {:else if endpoint.funding_limit === "unavailable"}
        <p class="text-sm text-muted-foreground">
            Request budget needs review. Ask the operator to verify the balance.
        </p>
    {:else if studio.workspace?.workspace_role === "viewer"}
        <p class="text-sm text-muted-foreground">
            Ask an operator to attach an inference budget before the first
            request.
        </p>
    {:else}
        <section
            aria-label="Inference budget"
            class="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3 text-sm"
        >
            <div class="flex flex-col gap-1">
                <strong class="font-medium">
                    Set a budget before your first request
                </strong>
                <p class="text-muted-foreground">
                    Choose a shared allowance. Every call holds money until you
                    reconcile its charge.
                </p>
            </div>
            <Button onclick={() => openInferenceBudgets(studio)}>
                Set up budget
            </Button>
        </section>
    {/if}
{/if}
