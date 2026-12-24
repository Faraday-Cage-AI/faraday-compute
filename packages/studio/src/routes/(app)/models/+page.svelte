<script lang="ts">
    import { onDestroy, untrack } from "svelte";
    import ColumnMenu from "#lib/features/models/column-menu.svelte";
    import { modelArchive, archiveSize } from "#lib/features/models/storage.ts";
    import {
        modelColumns,
        rememberModelColumns,
        type ModelColumn,
    } from "#lib/storage.ts";
    import SlidersHorizontalIcon from "@lucide/svelte/icons/sliders-horizontal";
    import { modelName, distinguish } from "#lib/features/models/identity.ts";
    import {
        maxCandidates,
        openInventoryComparison,
    } from "#lib/features/models/comparison.ts";
    import ArchiveStorage from "#lib/features/models/archive-storage.svelte";
    import CheckpointFilters from "#lib/features/models/checkpoint-filters.svelte";
    import Refresh from "@lucide/svelte/icons/refresh-cw";
    import Search from "@lucide/svelte/icons/search";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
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
        recoveredGrade,
        modelSessionAction,
        modelSessionRank,
        modelSessionStatus,
        sortModelsBySession,
    } from "#lib/features/models/session.ts";
    import { openNewPlan } from "#lib/features/plans/new-plan.ts";
    import PlanTable from "#lib/features/plans/plan-table.svelte";
    import { exportPoll, watchExports } from "#lib/features/models/exports.ts";
    import {
        managedRunTitle,
        managedStatusLabel,
    } from "#lib/features/training/managed.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { openManagedRunForm } from "#lib/features/training/run-form.ts";
    import { openSavedServing } from "#lib/features/training/serving.ts";
    import { date, timestamp, type DateInput } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import { resolve } from "$app/paths";

    import { page } from "$app/state";
    import { checkpointLink } from "#lib/features/models/sharing.ts";
    import SharedCheckpoint from "#lib/features/models/shared-checkpoint.svelte";
    import EvaluationLink from "#lib/features/models/evaluation-link.svelte";
    const studio = useStudio();
    const link = $derived(checkpointLink(page.url.searchParams));
    const searchId = $props.id();
    let table = $state<HTMLElement>();
    let visible = $state(true);

    const inventory = $derived(studio.modelInventory);
    const filterCount = $derived(Object.keys(inventory.filters).length);
    const searching = $derived(Boolean(inventory.query || filterCount));
    let expanded = $state(false);
    let columns = $derived(modelColumns(studio.workspaceId));
    function changeColumns(next: ModelColumn[]) {
        columns = next;
        rememberModelColumns(studio.workspaceId, next);
    }
    const catalog = $derived(studio.managed.catalog);
    const models = $derived(sortModelsBySession(inventory.items));
    const qualifiers = $derived(distinguish(models, modelName));
    const comparable = $derived(
        models.filter(
            (m) =>
                m.kind === "causal-lm" && m.access.allowed && !m.serving_from,
        ),
    );
    const limit = maxCandidates + 1;
    let selection = $state<string[]>([]);
    const modelById = (id: string) => comparable.find((m) => m.id === id);
    function selectionName(id: string) {
        const model = modelById(id);
        return model
            ? [modelName(model), qualifiers.get(id)].filter(Boolean).join(" · ")
            : "";
    }
    const sameVersion = $derived.by(() => {
        if (
            selection.length !== 1 ||
            inventory.loading ||
            inventory.next_cursor ||
            inventory.error ||
            inventory.errors.length
        )
            return [];
        const source = modelById(selection[0])?.source;
        if (
            source?.kind !== "datasets" ||
            !/^[a-f0-9]{64}$/.test(source.id ?? "")
        )
            return [];
        const ids = comparable
            .filter(
                (m) =>
                    m.source.kind === "datasets" &&
                    m.source.id === source.id &&
                    m.id !== selection[0],
            )
            .map((m) => m.id);
        return ids.length && ids.length <= maxCandidates
            ? [selection[0], ...ids]
            : [];
    });
    function toggleComparison(id: string) {
        if (selection.includes(id))
            selection = selection.filter((p) => p !== id);
        else if (selection.length < limit) selection = [...selection, id];
    }
    $effect(() => {
        void [
            studio.epoch,
            studio.workspaceId,
            studio.session?.email,
            studio.workspace?.workspace_role,
            inventory.filters,
            inventory.query,
        ];
        selection = [];
    });
    $effect(() => {
        const rows = comparable;
        const failed = inventory.error;
        untrack(() => {
            const keep = failed
                ? []
                : selection.filter((id) => rows.some((m) => m.id === id));
            if (keep.length !== selection.length) selection = keep;
        });
    });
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
            link === null &&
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

    $effect(() => {
        void [
            studio.page,
            studio.workspace,
            studio.detail,
            studio.form,
            studio.openForms,
            visible,
            inventory.awaiting.length,
        ];
        untrack(() => watchExports(studio));
    });

    onDestroy(() => {
        studio.polls.stop(modelSessionPoll);
        studio.polls.stop(exportPoll);
    });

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

{#snippet filters()}
    <div class="flex min-w-0 items-center gap-1">
        <label class="relative min-w-0 flex-1" for={searchId}>
            <span class="sr-only">Find a model</span>
            <Search
                aria-hidden="true"
                class="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground"
            />
            <Input
                id={searchId}
                type="search"
                maxlength={120}
                placeholder="Find a model"
                title="Name, dataset, run ID or weight hash"
                class="min-w-0 border-border pl-8 shadow-none lg:w-60"
                value={inventory.query}
                oninput={(event) =>
                    searchModelInventory(studio, event.currentTarget.value)}
            />
        </label>
        <Button
            variant="outline"
            aria-expanded={expanded}
            aria-controls="{searchId}-filters"
            onclick={() => (expanded = !expanded)}
        >
            <SlidersHorizontalIcon class="size-4" />
            <span class="max-sm:sr-only">Filters</span>{filterCount
                ? ` (${filterCount})`
                : ""}
        </Button>
        {#key studio.workspaceId}
            <ColumnMenu {columns} change={changeColumns} />
        {/key}
        <ActionButton
            size="icon"
            variant="ghost"
            aria-label="Refresh models"
            title="Refresh models"
            class="text-muted-foreground"
            action={() => refreshModelInventory(studio)}
        >
            <Refresh
                class={cn(inventory.loading && "motion-safe:animate-spin")}
            />
        </ActionButton>
    </div>
{/snippet}

{#snippet actions()}
    {#if comparable.length && !selection.length}
        <Button
            variant="outline"
            disabled={!!inventory.error || inventory.loading}
            onclick={() => openInventoryComparison(studio, selection)}
        >
            Compare
        </Button>
    {/if}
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

{#if link !== null}
    {#if link && link.workspace === studio.workspaceId && studio.connected && studio.workspace}
        {#key [studio.epoch, studio.workspaceId, studio.workspace.workspace_role, link.id].join("/")}
            <SharedCheckpoint id={link.id} workspace={link.workspace} />
        {/key}
    {:else if studio.workspace}
        <p role="alert">
            Open the original checkpoint link in its project workspace.
        </p>
    {/if}
{:else}
    <div class="flex flex-col gap-3">
        <PageHeading title="Models" {filters} {actions} />
        {#if page.url.hash?.startsWith("#review=") && page.url.searchParams.getAll("workspace").length === 1 && page.url.searchParams.get("workspace") === studio.workspaceId && studio.connected && (studio.workspace?.workspace_role === "admin" || studio.workspace?.workspace_role === "operator")}
            {#key [studio.epoch, studio.workspaceId, page.url.hash].join("/")}
                <EvaluationLink fragment={page.url.hash} />
            {/key}
        {/if}

        <section
            class="flex flex-col gap-3"
            aria-labelledby="{searchId}-heading"
        >
            <h2 id="{searchId}-heading" class="sr-only">Trained models</h2>
            <CheckpointFilters {expanded} id="{searchId}-filters" />
            {#if selection.length}
                <div
                    class="sticky top-0 z-10 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-lg border bg-background px-3 py-2 text-sm shadow-sm"
                >
                    <span
                        role="status"
                        class="mr-auto min-w-0 [overflow-wrap:anywhere]"
                    >
                        Baseline · {selectionName(selection[0])}
                        {#if selection.length === 2}
                            → {selectionName(selection[1])}
                        {:else if selection.length > 2}
                            · {selection.length} selected{selection.length ===
                            limit
                                ? " (limit reached)"
                                : ""}
                        {/if}
                    </span>
                    {#if sameVersion.length}
                        <Button
                            size="sm"
                            variant="outline"
                            class="max-sm:w-full"
                            title="Select matching checkpoints on this dataset version"
                            onclick={() => (selection = sameVersion)}
                        >
                            Select {sameVersion.length} from this dataset
                        </Button>
                    {/if}
                    <Button
                        size="sm"
                        variant="ghost"
                        aria-label="Clear selection"
                        onclick={() => (selection = [])}
                    >
                        Clear<span class="max-sm:hidden">selection</span>
                    </Button>
                    <Button
                        size="sm"
                        class="max-sm:ml-auto"
                        disabled={!!inventory.error || inventory.loading}
                        onclick={() =>
                            openInventoryComparison(studio, selection)}
                    >
                        {selection.length > 2
                            ? `Compare ${selection.length} models`
                            : selection.length === 2
                              ? "Compare models"
                              : "Choose second model"}
                    </Button>
                </div>
            {/if}
            <div role="status" class="flex flex-col gap-2 empty:hidden">
                {#each inventory.awaiting as id (id)}
                    {@const run = studio.managed.items.find(
                        (item) => item.id === id,
                    )}
                    <div class="flex flex-wrap items-center gap-2 text-sm">
                        <Button
                            variant="link"
                            size="sm"
                            onclick={() =>
                                openManagedRun(studio, run ?? { id })}
                        >
                            {run
                                ? managedRunTitle(run)
                                : "Run " + id.slice(0, 8)}
                        </Button>
                        <span class="text-muted-foreground">
                            {inventory.trainingError
                                ? "Checking training again…"
                                : run
                                  ? managedStatusLabel(run)
                                  : "Checking training…"}
                        </span>
                    </div>
                {/each}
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

            {#key studio.epoch}
                <ArchiveStorage
                    models={inventory.error ? [] : models}
                    partial={searching ||
                        inventory.loading ||
                        !!inventory.next_cursor ||
                        !!inventory.errors.length}
                />
            {/key}

            <div
                class="model-list border-y"
                bind:this={table}
                aria-busy={inventory.loading}
            >
                {#if models.length}
                    <Table.Root data-stacked>
                        <Table.Header>
                            <Table.Row>
                                <Table.Head scope="col">Model</Table.Head>
                                {#each columns as column (column)}
                                    <Table.Head scope="col">
                                        {column}
                                    </Table.Head>
                                {/each}
                                <Table.Head scope="col">
                                    <span class="sr-only">Actions</span>
                                </Table.Head>
                            </Table.Row>
                        </Table.Header>
                        <Table.Body>
                            {#each models as model (model.id)}
                                {@const name = modelName(model)}
                                {@const qualifier = qualifiers.get(model.id)}
                                {@const label = qualifier
                                    ? name + " · " + qualifier
                                    : name}
                                {@const subtitle = [
                                    !columns.includes("Base model") &&
                                        model.base_model !== name &&
                                        model.base_model,
                                    !columns.includes("Data origin") &&
                                        model.source.evidence_kind ===
                                            "synthetic" &&
                                        "Synthetic data",
                                ]
                                    .filter(Boolean)
                                    .join(" · ")}
                                {@const ready = modelSessionRank(model) === 0}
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
                                    class={cn(ready && "bg-success-soft/30")}
                                >
                                    <Table.Cell data-wide>
                                        <div
                                            class="flex min-w-0 items-start gap-2.5"
                                        >
                                            {#if (comparable.length > 1 || inventory.next_cursor) && comparable.includes(model)}
                                                <input
                                                    type="checkbox"
                                                    class="mt-0.5 size-4 shrink-0 cursor-pointer accent-primary disabled:cursor-default disabled:opacity-50"
                                                    aria-label="Select {label} for comparison"
                                                    title="Select for comparison"
                                                    checked={selection.includes(
                                                        model.id,
                                                    )}
                                                    disabled={!!inventory.error ||
                                                        (selection.length >=
                                                            limit &&
                                                            !selection.includes(
                                                                model.id,
                                                            ))}
                                                    onchange={() =>
                                                        toggleComparison(
                                                            model.id,
                                                        )}
                                                />
                                            {/if}
                                            <div
                                                class="flex min-w-0 flex-col items-start [overflow-wrap:anywhere] whitespace-normal"
                                            >
                                                <Button
                                                    variant="link"
                                                    class="h-auto max-w-full flex-wrap justify-start gap-x-2 gap-y-0 px-0 text-left whitespace-normal text-foreground hover:text-primary"
                                                    data-id={model.id}
                                                    data-action="open"
                                                    onclick={() =>
                                                        openTrainedModel(
                                                            studio,
                                                            model,
                                                        )}
                                                >
                                                    {name}
                                                    {#if qualifier}
                                                        <span
                                                            class="text-xs font-normal text-muted-foreground tabular-nums"
                                                        >
                                                            {qualifier}
                                                        </span>
                                                    {/if}
                                                </Button>
                                                {#if subtitle}
                                                    <small
                                                        class="text-xs text-muted-foreground"
                                                    >
                                                        {subtitle}
                                                    </small>
                                                {/if}
                                            </div>
                                        </div>
                                    </Table.Cell>
                                    {#each columns as column (column)}
                                        <Table.Cell
                                            data-label={column}
                                            class={cn(
                                                (column === "Updated" ||
                                                    column === "Created") &&
                                                    "text-muted-foreground",
                                            )}
                                        >
                                            {#if column === "Method"}
                                                {modelMethodLabel(model)}
                                            {:else if column === "Evaluation"}
                                                {@const grade =
                                                    recoveredGrade(model)}
                                                {#if grade}
                                                    <Button
                                                        variant="link"
                                                        class="h-auto p-0"
                                                        aria-label="View recheck for {label}"
                                                        disabled={!!inventory.error}
                                                        onclick={() =>
                                                            openManagedRun(
                                                                studio,
                                                                { id: grade },
                                                            )}
                                                    >
                                                        View recheck
                                                    </Button>
                                                {:else if evaluation.tone !== null}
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
                                            {:else if column === "Inference"}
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
                                            {:else if column === "Updated"}
                                                {date(model.updated_at)}
                                            {:else if column === "Run ID"}
                                                <code
                                                    class="block max-w-44 text-xs break-all whitespace-normal select-all"
                                                >
                                                    {model.id}
                                                </code>
                                            {:else if column === "Base model"}
                                                <span
                                                    class="block max-w-52 [overflow-wrap:anywhere] whitespace-normal"
                                                >
                                                    {model.base_model || "—"}
                                                </span>
                                            {:else if column === "Created"}
                                                {timestamp(model.created_at)}
                                            {:else if column === "Training steps"}
                                                {!inventory.error &&
                                                model.access.allowed
                                                    ? (model.training?.steps ??
                                                      "—")
                                                    : "—"}
                                            {:else}
                                                {@const archive =
                                                    inventory.error
                                                        ? null
                                                        : modelArchive(model)}
                                                {@const metadata =
                                                    !inventory.error &&
                                                    model.access.allowed
                                                        ? model.metadata
                                                        : undefined}
                                                {#if column === "Project"}
                                                    <span
                                                        class="block max-w-44 [overflow-wrap:anywhere] whitespace-normal"
                                                    >
                                                        {metadata?.project ??
                                                            archive?.project ??
                                                            "—"}
                                                    </span>
                                                {:else if column === "Owner"}
                                                    {metadata
                                                        ? {
                                                              mine: "You",
                                                              member: "Member",
                                                              operator:
                                                                  "Operator key",
                                                              unknown:
                                                                  "Unknown",
                                                          }[metadata.owner]
                                                        : "—"}
                                                {:else if column === "LoRA rank"}
                                                    {metadata?.lora_rank ?? "—"}
                                                {:else if column === "Data origin"}
                                                    {metadata
                                                        ? metadata.evidence_kind ===
                                                          "customer"
                                                            ? "Customer"
                                                            : "Synthetic"
                                                        : "—"}
                                                {:else if column === "Starting weights"}
                                                    {metadata
                                                        ? metadata.starting_point ===
                                                          "base"
                                                            ? "Base model"
                                                            : "Checkpoint"
                                                        : "—"}
                                                {:else if column === "Archive size"}
                                                    {archive
                                                        ? archiveSize(
                                                              archive.archive_bytes,
                                                          )
                                                        : "—"}
                                                {/if}
                                            {/if}
                                        </Table.Cell>
                                    {/each}
                                    <Table.Cell
                                        data-wide
                                        data-model-actions={quick.kind}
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
                                                    aria-label="Run batch {label}"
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
                                                aria-label="Try model {label}"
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
                                                aria-label="View session {label}"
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
                                                aria-label="Start inference {label}"
                                                action={() =>
                                                    openSavedServing(studio, {
                                                        id: model.id,
                                                    })}
                                            >
                                                Start inference
                                            </ActionButton>
                                        {:else}
                                            <Button
                                                variant="ghost"
                                                size="icon-sm"
                                                data-id={model.id}
                                                data-action="quick"
                                                aria-label="View model {label}"
                                                title="View model"
                                                class="text-muted-foreground"
                                                onclick={() =>
                                                    openTrainedModel(
                                                        studio,
                                                        model,
                                                    )}
                                            >
                                                <ChevronRightIcon />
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
                    <p class="p-6 text-center text-sm text-muted-foreground">
                        Models could not be loaded completely.
                    </p>
                {:else if searching}
                    <EmptyState
                        title="No matching models"
                        description="Try a different name, dataset, run ID or weight hash."
                        icon={Search}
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

        <Collapsible.Root>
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
{/if}

<style>
    /* A sidebar can leave less room than the six inventory columns need. */
    @container studio-table (570px < width <= 58rem) {
        .model-list :global(table),
        .model-list :global(tbody) {
            display: block;
        }
        .model-list :global(thead) {
            display: none;
        }
        .model-list :global(tr) {
            display: grid;
            align-items: center;
            grid-template-columns: repeat(4, minmax(0, 1fr));
            gap: 1rem;
            padding: 1rem;
        }
        .model-list :global(td) {
            min-width: 0;
            padding: 0;
            white-space: normal;
            overflow-wrap: anywhere;
        }
        .model-list :global(td[data-wide]) {
            grid-column: span 2;
        }
        .model-list :global(td[data-model-actions]) {
            grid-area: 1 / 3 / 2 / 5;
        }
        .model-list :global(td[data-label]::before) {
            display: block;
            content: attr(data-label);
            font-size: var(--text-xs);
            color: var(--muted-foreground);
            margin-bottom: 0.25rem;
        }
    }
    @container studio-table (width <= 570px) {
        .model-list
            :global(tr:has([data-model-actions="view"]) td:first-child) {
            grid-area: 1 / 1 / 2 / -1;
            padding-inline-end: 3rem;
        }
        .model-list :global(td[data-model-actions="view"]) {
            grid-area: 1 / 2 / 2 / 3;
            justify-self: end;
            align-self: center;
        }
        .model-list :global(td[data-model-actions] button) {
            min-height: 2.5rem;
        }
    }
    .model-list :global([data-slot="badge"]) {
        background: transparent;
        padding-inline: 0;
        font-size: inherit;
        white-space: normal;
        max-width: 100%;
        height: auto;
        font-weight: 450;
        font-variant-numeric: tabular-nums;
    }
    .model-list :global([data-label="Inference"] [data-slot="badge"]::before) {
        content: "";
        border-radius: 50%;
        width: 5px;
        height: 5px;
        margin-inline-end: 0.25rem;
        background-color: currentColor;
    }
</style>
