<!--
    @component
    "Budgets": every inference budget, shared across endpoints. Each can be reviewed, or
    attached to the playground's endpoint when that endpoint has no budget yet.
-->
<script lang="ts">
    import { resolve } from "$app/paths";
    import { onMount, untrack } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceBudget } from "../open.ts";
    import type { InferenceBudget } from "../types.ts";
    import { currentEndpoint } from "./budgets.ts";
    import { openAttachBudget, openCreateBudget } from "./forms.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const key = untrack(() => detail.key);
    const epoch = untrack(() => studio.epoch);
    const endpoint = $derived(currentEndpoint(studio));

    let budgets = $state.raw<InferenceBudget[] | null>(null);
    let failure = $state("");

    const current = () =>
        epoch === studio.epoch &&
        studio.connected &&
        studio.detail?.key === key;

    onMount(async () => {
        try {
            const loaded = await studio.api<InferenceBudget[]>(
                "/v1/inference/budgets",
            );
            if (current()) budgets = loaded;
        } catch (error) {
            if (current())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    });
</script>

<div class="flex flex-col gap-4 text-sm">
    <p>
        These limits apply to attached endpoints.
        <a class="text-primary underline" href={resolve("/(app)/budgets")}>
            Workspace budgets
        </a>
        also cover training and evaluations. This does not cap your AWS bill.
    </p>
    {#if studio.workspace?.workspace_role !== "viewer"}
        <div>
            <Button onclick={() => openCreateBudget(studio)}>
                Create budget
            </Button>
        </div>
    {/if}
    {#if failure}
        <Alert.Root variant="destructive">
            <Alert.Title>Budgets could not be loaded.</Alert.Title>
            <Alert.Description>{failure}</Alert.Description>
        </Alert.Root>
    {:else if !budgets}
        <div class="flex flex-col gap-2" aria-busy="true">
            <span class="sr-only">Loading budgets…</span>
            <Skeleton class="h-14 w-full" />
        </div>
    {:else if budgets.length}
        <ul class="flex flex-col gap-2" aria-label="Budgets">
            {#each budgets as budget (budget.config.name)}
                <li
                    class="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3"
                >
                    <div class="flex min-w-0 flex-col gap-1">
                        <strong class="font-medium break-all">
                            {budget.config.name}
                        </strong>
                        <p class="text-muted-foreground">
                            {budget.config.project} · {budgetMoney(
                                budget.available_usd,
                            )} available of {budgetMoney(budget.config.max_usd)}
                        </p>
                        <div>
                            <Badge
                                variant={budget.enabled
                                    ? "success"
                                    : "secondary"}
                            >
                                {budget.enabled ? "Active" : "Paused"}
                            </Badge>
                        </div>
                    </div>
                    <div class="flex flex-wrap gap-2">
                        <Button
                            variant="outline"
                            aria-label={`Review ${budget.config.name}`}
                            onclick={() =>
                                openInferenceBudget(studio, budget.config.name)}
                        >
                            Review
                        </Button>
                        {#if studio.workspace?.workspace_role !== "viewer" && endpoint && !endpoint.budget && endpoint.funding_limit !== "unavailable"}
                            {@const target = endpoint.config.name}
                            <ActionButton
                                aria-label={`Attach ${budget.config.name}`}
                                action={() =>
                                    openAttachBudget(
                                        studio,
                                        budget.config.name,
                                        target,
                                    )}
                            >
                                Attach
                            </ActionButton>
                        {/if}
                    </div>
                </li>
            {/each}
        </ul>
    {:else}
        <p class="text-muted-foreground">
            {studio.workspace?.workspace_role === "viewer"
                ? "No budgets yet. Ask an operator to set one up."
                : "No budgets yet. Create one, then attach it to an endpoint."}
        </p>
    {/if}
</div>
