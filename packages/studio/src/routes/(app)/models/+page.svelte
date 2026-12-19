<script lang="ts">
    import { onDestroy, untrack } from "svelte";
    import SlidersHorizontalIcon from "@lucide/svelte/icons/sliders-horizontal";
    import CheckpointFilters from "#lib/features/models/checkpoint-filters.svelte";
    import BoxIcon from "@lucide/svelte/icons/box";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import {
        modelSessionPoll,
        refreshModelInventory,
        searchModelInventory,
        watchModelSessions,
    } from "#lib/features/models/inventory.ts";
    import { openModelBatch } from "#lib/features/models/batch-form.svelte.ts";
    import ModelBadge from "#lib/features/models/model-badge.svelte";
    import {
        openTrainedModel,
        tryOwnedModel,
    } from "#lib/features/models/open.ts";
    import {
        modelEvaluationLabel,
        modelMethodLabel,
        modelSessionAction,
        modelSessionRank,
        modelSessionStatus,
        sortModelsBySession,
    } from "#lib/features/models/session.ts";
    import { openNewPlan } from "#lib/features/plans/new-plan.ts";
    import PlanTable from "#lib/features/plans/plan-table.svelte";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { openManagedRunForm } from "#lib/features/training/run-form.ts";
    import { openSavedServing } from "#lib/features/training/serving.ts";
    import { date, timestamp, type DateInput } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { resolve } from "$app/paths";

    const studio = useStudio();
    const searchId = $props.id();
    let table = $state<HTMLElement>();
    let visible = $state(true);

    const inventory = $derived(studio.modelInventory);
    const filterCount = $derived(Object.keys(inventory.filters).length);
    const searching = $derived(Boolean(inventory.query || filterCount));
    let expanded = $state(false);
    const catalog = $derived(studio.managed.catalog);
    const models = $derived(sortModelsBySession(inventory.items));
    const servingPlans = $derived(
        studio.plans.filter((plan) => plan.spec.kind === "model"),
    );
    const footer = $derived(
        inventory.loading
            ? "Loading…"
            : inventory.checked_at
              ? `${inventory.items.length} ${inventory.items.length === 1 ? "model" : "models"} shown · Checked ${timestamp(inventory.checked_at as DateInput)}`
              : "",
    );

    // Loads the first page once the workspace is open, and again after a change such as
    // a new serving session marked the list stale. A failed read waits for Refresh.
    $effect(() => {
        const s = studio.modelInventory;
        if (
            studio.page === "models" &&
            studio.workspace &&
            studio.connected &&
            !s.loaded &&
            !s.loading &&
            !s.error
        )
            untrack(() => void refreshModelInventory(studio));
    });

    // Session status reads pause behind dialogs and in hidden tabs.
    $effect(() => {
        void [
            studio.page,
            studio.workspace,
            studio.detail,
            studio.form,
            studio.openForms,
            visible,
        ];
        untrack(() => watchModelSessions(studio));
    });

    onDestroy(() => studio.polls.stop(modelSessionPoll));

    // A replaced row can swap its quick action button; keep keyboard focus on that row.
    let focused: { id: string; action: string } | null = null;
    $effect.pre(() => {
        void inventory.items;
        const element = document.activeElement;
        focused =
            table?.contains(element) &&
            element instanceof HTMLElement &&
            element.dataset.id
                ? {
                      id: element.dataset.id,
                      action: element.dataset.action ?? "",
                  }
                : null;
    });
    $effect(() => {
        void inventory.items;
        const target = focused;
        focused = null;
        if (!target || !table || table.contains(document.activeElement)) return;
        const choices = [
            ...table.querySelectorAll<HTMLElement>("button[data-id]"),
        ].filter((button) => button.dataset.id === target.id);
        (
            choices.find((button) => button.dataset.action === target.action) ??
            choices[0]
        )?.focus({ preventScroll: true });
    });
</script>

<svelte:document onvisibilitychange={() => (visible = !document.hidden)} />

{#snippet actions()}
    <a
        href={resolve("/(app)/inference")}
        class={buttonVariants({ variant: "outline" })}
    >
        Inference
    </a>
    {#if catalog?.available}
        <ActionButton
            disabled={Boolean(studio.managed.pending)}
            action={() => openManagedRunForm(studio)}
        >
            <PlusIcon data-icon="inline-start" />
            New run
        </ActionButton>
    {:else if models.length || searching || inventory.error || inventory.errors.length}
        <a href={resolve("/(app)/training")} class={buttonVariants()}>
            View training
        </a>
    {/if}
{/snippet}

<div class="flex flex-col gap-4">
    <PageHeading title="Models" {actions} />

    <section class="flex flex-col gap-3" aria-labelledby="{searchId}-heading">
        <div class="flex flex-wrap items-center justify-between gap-3">
            <h2 id="{searchId}-heading" class="text-base font-semibold">
                Trained models
            </h2>
            <div class="flex w-full flex-wrap items-center gap-2 sm:w-auto">
                <label class="sr-only" for={searchId}>Find a model</label>
                <Input
                    id={searchId}
                    type="search"
                    maxlength={120}
                    placeholder="Name, dataset, ID or hash"
                    class="min-w-0 basis-full sm:w-64 sm:basis-auto"
                    value={inventory.query}
                    oninput={(event) =>
                        searchModelInventory(studio, event.currentTarget.value)}
                />
                <Button
                    variant="outline"
                    aria-expanded={expanded}
                    aria-controls="{searchId}-filters"
                    onclick={() => (expanded = !expanded)}
                >
                    <SlidersHorizontalIcon class="size-4" />
                    Filters{filterCount ? ` (${filterCount})` : ""}
                </Button>
                <ActionButton
                    variant="outline"
                    action={() => refreshModelInventory(studio)}
                >
                    Refresh
                </ActionButton>
            </div>
        </div>

        <CheckpointFilters {expanded} id="{searchId}-filters" />
        <div role="status" class="flex flex-col gap-2 empty:hidden">
            {#if inventory.sessionError}
                <Alert.Root variant="destructive">
                    <TriangleAlertIcon />
                    <Alert.Title>
                        Session updates interrupted. Retrying…
                    </Alert.Title>
                </Alert.Root>
            {/if}
            {#if inventory.error}
                <Alert.Root variant="destructive">
                    <TriangleAlertIcon />
                    <Alert.Title>{inventory.error}</Alert.Title>
                </Alert.Root>
            {/if}
            {#if inventory.errors.length}
                <Alert.Root variant="destructive">
                    <TriangleAlertIcon />
                    <Alert.Title>
                        {inventory.errors.length} model records could not be verified
                        on this page. An operator needs to check storage.
                    </Alert.Title>
                </Alert.Root>
            {/if}
        </div>

        <Card.Root
            size="sm"
            class={!models.length && !searching ? "ring-0" : undefined}
        >
            <Card.Content>
                <div bind:this={table} aria-busy={inventory.loading}>
                    {#if models.length}
                        <Table.Root data-stacked>
                            <Table.Header>
                                <Table.Row>
                                    <Table.Head>Model</Table.Head>
                                    <Table.Head>Method</Table.Head>
                                    <Table.Head>Evaluation</Table.Head>
                                    <Table.Head>Inference</Table.Head>
                                    <Table.Head>Updated</Table.Head>
                                    <Table.Head>
                                        <span class="sr-only">Actions</span>
                                    </Table.Head>
                                </Table.Row>
                            </Table.Header>
                            <Table.Body>
                                {#each models as model (model.id)}
                                    {@const ready =
                                        modelSessionRank(model) === 0}
                                    {@const status = modelSessionStatus(
                                        model,
                                        catalog,
                                    )}
                                    {@const evaluation =
                                        modelEvaluationLabel(model)}
                                    {@const quick = modelSessionAction(
                                        model,
                                        catalog,
                                    )}
                                    <Table.Row
                                        data-ready={ready || undefined}
                                        class={cn(
                                            ready && "bg-success-soft/40",
                                        )}
                                    >
                                        <Table.Cell data-wide>
                                            <div
                                                class="flex flex-col items-start"
                                            >
                                                <Button
                                                    variant="link"
                                                    class="h-auto px-0 whitespace-normal"
                                                    data-id={model.id}
                                                    data-action="open"
                                                    onclick={() =>
                                                        openTrainedModel(
                                                            studio,
                                                            model,
                                                        )}
                                                >
                                                    {model.name}
                                                </Button>
                                                <small
                                                    class="text-xs text-muted-foreground"
                                                >
                                                    {model.base_model ??
                                                        ""}{model.source
                                                        .evidence_kind ===
                                                    "synthetic"
                                                        ? " · Synthetic data"
                                                        : ""}
                                                </small>
                                            </div>
                                        </Table.Cell>
                                        <Table.Cell data-label="Method">
                                            {modelMethodLabel(model)}
                                        </Table.Cell>
                                        <Table.Cell data-label="Evaluation">
                                            {#if evaluation.tone !== null}
                                                <ModelBadge
                                                    label={evaluation.label}
                                                    tone={evaluation.tone}
                                                />
                                            {:else}
                                                <span
                                                    class="text-muted-foreground"
                                                >
                                                    {evaluation.label}
                                                </span>
                                            {/if}
                                        </Table.Cell>
                                        <Table.Cell data-label="Inference">
                                            <div
                                                class="flex flex-col items-start gap-0.5"
                                            >
                                                <ModelBadge
                                                    label={status.label}
                                                    tone={status.tone}
                                                />
                                                {#if status.detail}
                                                    <small
                                                        class="text-xs text-muted-foreground"
                                                    >
                                                        {status.detail}
                                                    </small>
                                                {/if}
                                            </div>
                                        </Table.Cell>
                                        <Table.Cell
                                            data-label="Updated"
                                            class="text-muted-foreground"
                                        >
                                            {date(model.updated_at)}
                                        </Table.Cell>
                                        <Table.Cell
                                            data-wide
                                            class="text-right"
                                        >
                                            {#if quick.kind === "try"}
                                                {#if quick.batch}
                                                    <ActionButton
                                                        variant="secondary"
                                                        size="sm"
                                                        class="mr-2"
                                                        data-id={model.id}
                                                        data-action="batch"
                                                        aria-label="Run batch {model.name}"
                                                        action={() =>
                                                            openModelBatch(
                                                                studio,
                                                                model.id,
                                                            )}
                                                    >
                                                        Run batch
                                                    </ActionButton>
                                                {/if}
                                                <ActionButton
                                                    size="sm"
                                                    data-id={model.id}
                                                    data-action="quick"
                                                    aria-label="Try model {model.name}"
                                                    action={() =>
                                                        tryOwnedModel(
                                                            studio,
                                                            model.id,
                                                        )}
                                                >
                                                    Try model
                                                </ActionButton>
                                            {:else if quick.kind === "session"}
                                                <Button
                                                    variant="outline"
                                                    size="sm"
                                                    data-id={model.id}
                                                    data-action="quick"
                                                    aria-label="View session {model.name}"
                                                    onclick={() =>
                                                        openManagedRun(studio, {
                                                            id: quick.session,
                                                        })}
                                                >
                                                    View session
                                                </Button>
                                            {:else if quick.kind === "start"}
                                                <ActionButton
                                                    variant="outline"
                                                    size="sm"
                                                    data-id={model.id}
                                                    data-action="quick"
                                                    aria-label="Start inference {model.name}"
                                                    action={() =>
                                                        openSavedServing(
                                                            studio,
                                                            {
                                                                id: model.id,
                                                            },
                                                        )}
                                                >
                                                    Start inference
                                                </ActionButton>
                                            {:else}
                                                <Button
                                                    variant="ghost"
                                                    size="sm"
                                                    data-id={model.id}
                                                    data-action="quick"
                                                    aria-label="View model {model.name}"
                                                    onclick={() =>
                                                        openTrainedModel(
                                                            studio,
                                                            model,
                                                        )}
                                                >
                                                    View model
                                                </Button>
                                            {/if}
                                        </Table.Cell>
                                    </Table.Row>
                                {/each}
                            </Table.Body>
                        </Table.Root>
                    {:else if inventory.loading || (!inventory.loaded && !inventory.error)}
                        <p
                            role="status"
                            class="p-6 text-center text-sm text-muted-foreground"
                        >
                            Loading models…
                        </p>
                    {:else if inventory.error || inventory.errors.length}
                        <p
                            class="p-6 text-center text-sm text-muted-foreground"
                        >
                            Models could not be loaded completely.
                        </p>
                    {:else if searching}
                        <EmptyState
                            title="No matching models"
                            description="Try a different name, dataset, run ID or weight hash."
                            icon={BoxIcon}
                        />
                    {:else}
                        <EmptyState
                            title="No trained models yet"
                            artwork="model"
                            description="Your weights and evaluation results will appear here after training."
                        >
                            {#snippet action()}
                                <a
                                    href={resolve("/(app)/training")}
                                    class={buttonVariants({
                                        variant: catalog?.available
                                            ? "outline"
                                            : "default",
                                        class: "rounded-lg px-4",
                                    })}
                                >
                                    View training
                                </a>
                            {/snippet}
                        </EmptyState>
                    {/if}
                </div>
            </Card.Content>
        </Card.Root>

        <div
            class="flex flex-wrap items-center justify-between gap-3 text-xs text-muted-foreground"
        >
            <span role="status">{footer}</span>
            {#if inventory.next_cursor}
                <ActionButton
                    variant="outline"
                    size="sm"
                    disabled={inventory.loading}
                    action={() => refreshModelInventory(studio, true)}
                >
                    Load more
                </ActionButton>
            {/if}
        </div>
    </section>

    <Collapsible.Root class="border-t pt-3">
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/plans -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/plans:rotate-90"
            />
            Advanced serving plans
        </Collapsible.Trigger>
        <Collapsible.Content class="flex flex-col items-start gap-3 pt-3">
            <ActionButton
                variant="outline"
                action={() => openNewPlan(studio, { kind: "model" })}
            >
                New serving plan
            </ActionButton>
            <div class="w-full">
                <PlanTable plans={servingPlans} createKind="model" />
            </div>
        </Collapsible.Content>
    </Collapsible.Root>
</div>
