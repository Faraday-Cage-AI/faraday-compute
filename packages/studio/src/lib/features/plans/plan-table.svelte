<!--
    @component
    A table of plans the page already filtered. Each name opens the plan. Without rows it
    shows `emptyNote` when there is no filter, or an empty state that offers a new plan
    of `createKind`.
-->
<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { date, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openNewPlan } from "./new-plan.ts";
    import { openPlan } from "./open.ts";
    import type { Plan, PlanKind } from "./types.ts";

    interface Props {
        plans: readonly Plan[];
        /** Adds the Type column. */
        showKind?: boolean;
        /** The kind the empty state's "Create plan" button creates. No button when left out. */
        createKind?: PlanKind | null;
        /** Shown instead of the empty state when there are no plans and no filter. */
        emptyNote?: string;
    }

    let { plans, showKind = false, createKind, emptyNote }: Props = $props();

    const studio = useStudio();
</script>

{#if plans.length}
    <Table.Root data-stacked>
        <Table.Header>
            <Table.Row>
                <Table.Head>Name</Table.Head>
                {#if showKind}
                    <Table.Head>Type</Table.Head>
                {/if}
                <Table.Head>State</Table.Head>
                <Table.Head>Created</Table.Head>
                <Table.Head><span class="sr-only">Actions</span></Table.Head>
            </Table.Row>
        </Table.Header>
        <Table.Body>
            {#each plans as plan (plan.id)}
                <Table.Row>
                    <Table.Cell data-wide>
                        <div class="flex flex-col items-start">
                            <Button
                                variant="link"
                                class="h-auto px-0 whitespace-normal"
                                onclick={() => openPlan(studio, plan)}
                            >
                                {plan.spec.name}
                            </Button>
                            <small
                                class="font-mono text-xs text-muted-foreground"
                            >
                                {short(plan.id)}
                            </small>
                        </div>
                    </Table.Cell>
                    {#if showKind}
                        <Table.Cell data-label="Type">
                            {plan.spec.kind}
                        </Table.Cell>
                    {/if}
                    <Table.Cell data-label="State">
                        <StatusBadge status={plan.status} />
                    </Table.Cell>
                    <Table.Cell data-label="Created">
                        {date(plan.created_at)}
                    </Table.Cell>
                    <Table.Cell class="text-right">
                        <Button
                            variant="ghost"
                            size="sm"
                            aria-label="Open {plan.spec.name}"
                            onclick={() => openPlan(studio, plan)}
                        >
                            Open
                        </Button>
                    </Table.Cell>
                </Table.Row>
            {/each}
        </Table.Body>
    </Table.Root>
{:else if emptyNote && !studio.filter}
    <p class="text-sm text-muted-foreground">{emptyNote}</p>
{:else if studio.filter}
    <EmptyState
        title="No matching plans"
        description="Try another name or ID."
    />
{:else}
    <EmptyState
        title="No plans yet"
        description="Create a plan to review its configuration and Kubernetes resources."
        action={createKind ? createPlan : undefined}
    />
{/if}

{#snippet createPlan()}
    <ActionButton
        variant="outline"
        action={() => createKind && openNewPlan(studio, { kind: createKind })}
    >
        Create plan
    </ActionButton>
{/snippet}
