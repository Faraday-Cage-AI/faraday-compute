<script lang="ts">
    import CustomerCompute from "#lib/features/training/customer-compute.svelte";
    import McpReview from "#lib/features/training/mcp-review.svelte";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import FieldDrawing from "#lib/components/studio/field-drawing.svelte";
    import { onMount, tick, untrack } from "svelte";
    import { trainingDetailViews } from "#lib/features/training/detail-views.ts";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import RefreshIcon from "@lucide/svelte/icons/refresh-cw";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import { resolve } from "$app/paths";
    import { page } from "$app/state";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import FilterInput from "#lib/components/studio/filter-input.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import UploadTrainer from "#lib/features/data/upload-trainer.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import {
        NativeSelect,
        NativeSelectOption,
    } from "#lib/components/ui/native-select/index.js";
    import * as Tabs from "#lib/components/ui/tabs/index.js";
    import { openNewPlan } from "#lib/features/plans/new-plan.ts";
    import PlanTable from "#lib/features/plans/plan-table.svelte";
    import { plansOf } from "#lib/features/plans/plan-fields.ts";
    import { openNewLearningDraft } from "#lib/features/training/draft-form.ts";
    import DraftsPanel from "#lib/features/training/drafts-panel.svelte";
    import LocalLora from "#lib/features/training/local-lora.svelte";
    import PendingSubmission from "#lib/features/training/pending-submission.svelte";
    import ManagedAllowance from "#lib/features/training/managed-allowance.svelte";
    import {
        clearManagedFilters,
        exactManagedId,
        managedAvailability,
        managedCheckedTime,
        managedListSummary,
        managedModelChoices,
        matchingManagedRuns,
        refreshManagedRuns,
        startManagedListPolling,
    } from "#lib/features/training/managed.ts";
    import { trainingMethodOptions } from "#lib/features/training/methods.ts";
    import RunTable from "#lib/features/training/run-table.svelte";
    import RecordsPanel from "#lib/features/training/records-panel.svelte";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { openManagedRunForm } from "#lib/features/training/run-form.ts";
    import type { ManagedState } from "#lib/features/training/types.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";

    const studio = useStudio();

    // The operator also serves Studio's JavaScript. Keep the run screen
    // available on Training when the gateway stops serving both.
    onMount(() => {
        void trainingDetailViews["managed-run"]().catch(() => {
            // DetailBody handles an unavailable module when the user opens it.
        });
    });
    let editor = $state<{
        epoch: number;
        sample: boolean;
        draft?: ManagedState["draftUpload"];
    }>();
    let editorRoot = $state<HTMLElement>();
    let opener: HTMLElement | undefined;
    const uploading = $derived(editor?.epoch === studio.epoch);

    async function openUpload(button: HTMLElement, sample = false) {
        opener = button;
        editor = { epoch: studio.epoch, sample };
        await tick();
        editorRoot?.focus();
    }

    async function closeUpload() {
        editor = undefined;
        await tick();
        if (opener?.isConnected) opener.focus();
    }

    const managed = $derived(studio.managed);
    // Hand off the selected draft once. No names or dataset IDs enter the URL.
    $effect(() => {
        const target = managed.draftUpload;
        if (!target) return;
        managed.draftUpload = undefined;
        if (
            studio.connected &&
            studio.epoch === target.epoch &&
            studio.workspace?.workspace_role !== "viewer" &&
            !editor &&
            !studio.form &&
            !studio.detail
        ) {
            opener = undefined;
            managed.tab = "drafts";
            editor = { epoch: target.epoch, sample: false, draft: target };
            void tick().then(() => editorRoot?.focus());
        }
    });
    const runs = $derived(matchingManagedRuns(managed, studio.filter));
    const lookupId = $derived(
        studio.connected ? exactManagedId(studio.filter) : null,
    );
    const summary = $derived(managedListSummary(managed, studio.filter));
    const showFilters = $derived(managed.items.length > 0 || summary.filtered);
    const availability = $derived(managedAvailability(managed));
    const hasTrialDrafts = $derived(
        studio.trainingDrafts.items.some(
            (item) =>
                item.improvement_target === "local" ||
                item.improvement_target === "aws",
        ),
    );
    const models = $derived(managedModelChoices(managed));
    const trainingPlans = $derived(plansOf(studio.plans, "training"));
    const createRun = $derived(
        managed.tab === "runs" &&
            Boolean(managed.catalog?.available || managed.pending),
    );
    let listStatus = $state("");
    let refreshing = $state(false);
    let waiting = $state(false);
    const updates = $derived(managed.listUpdates);

    function reportList(message: string, paused: boolean) {
        listStatus = message;
        waiting = !!message && !paused;
    }

    async function refreshList() {
        const schedule = updates;
        if (refreshing || waiting) return;
        refreshing = true;
        schedule.reset();
        try {
            await refreshManagedRuns(studio);
            if (updates === schedule) reportList("", false);
        } catch (error) {
            if (updates === schedule) {
                schedule.interrupted(error);
                reportList(schedule.message, schedule.paused);
            }
        } finally {
            refreshing = false;
        }
    }

    const tabs: ManagedState["tab"][] = ["runs", "recorded", "drafts"];
    function selectTab(value: string) {
        if (!tabs.includes(value as ManagedState["tab"])) return;
        studio.managed.tab = value as ManagedState["tab"];
        studio.filter = "";
    }

    // A previous visit may have left Drafts or Recorded selected.
    const reviewingHolds = $derived(
        page.url.searchParams.get("review") === "holds",
    );
    $effect(() => {
        if (reviewingHolds) untrack(() => selectTab("runs"));
        else if (
            page.url.searchParams.get("tab") === "recorded" &&
            !page.url.hash
        )
            untrack(() => selectTab("recorded"));
    });

    const statusFilters: [ManagedState["filter"], string][] = [
        ["all", "All"],
        ["active", "Active"],
        ["inactive", "Finished"],
    ];

    // A background poll must not change the destination while a file is
    // being reviewed or race a user-initiated profile refresh.
    $effect(() => {
        if (
            managed.tab !== "runs" ||
            uploading ||
            managed.refreshingProfile ||
            refreshing ||
            !studio.connected ||
            !studio.workspace ||
            studio.form ||
            studio.detail
        )
            return;
        const schedule = updates;
        reportList(schedule.message, schedule.paused);
        return untrack(() =>
            startManagedListPolling(studio, reportList, schedule),
        );
    });
</script>

{#snippet actions()}
    <McpLauncher quiet goal={managed.items.length ? "runs" : "train"} />
    {#if studio.workspace?.workspace_role !== "viewer"}
        <Button
            variant={createRun ? "outline" : "default"}
            onclick={(event) => void openUpload(event.currentTarget)}
        >
            Upload and train
        </Button>
        {#if createRun}
            <ActionButton
                disabled={Boolean(
                    managed.pending ||
                    managed.catalog?.inference_budget_unavailable,
                )}
                action={() => openManagedRunForm(studio)}
            >
                <PlusIcon data-icon="inline-start" />
                New run
            </ActionButton>
        {:else}
            <Button
                variant="outline"
                onclick={() => openNewLearningDraft(studio)}
            >
                <PlusIcon data-icon="inline-start" />
                New draft
            </Button>
        {/if}
    {/if}
{/snippet}

{#snippet availabilityNotice()}
    {#if availability.kind === "error"}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>{availability.message}</Alert.Title>
            <Alert.Action>
                <ActionButton
                    variant="outline"
                    size="sm"
                    disabled={waiting || refreshing}
                    action={refreshList}
                >
                    Retry
                </ActionButton>
            </Alert.Action>
        </Alert.Root>
    {:else if availability.kind === "setup" && !managed.catalog?.customer_setup_only}
        <div
            class="flex flex-wrap items-center gap-1 text-sm text-muted-foreground"
        >
            <span class="inline-flex items-center gap-2">
                <span class="size-2 rounded-full bg-muted-foreground/60"
                ></span>{availability.status}
            </span>
            <Button
                variant="link"
                size="sm"
                href={resolve("/(app)/deployment")}
            >
                Set up compute
            </Button>
            <Collapsible.Root
                class="flex-1 basis-auto data-[state=open]:basis-full"
            >
                <Collapsible.Trigger
                    class={cn(
                        buttonVariants({ variant: "ghost", size: "sm" }),
                        "group/setup max-sm:px-1",
                    )}
                >
                    <ChevronRightIcon
                        data-icon="inline-start"
                        class="transition-transform group-data-[state=open]/setup:rotate-90 motion-reduce:transition-none"
                    />
                    Details
                </Collapsible.Trigger>
                <Collapsible.Content>
                    <p class="text-sm text-muted-foreground">
                        {availability.reason}
                    </p>
                </Collapsible.Content>
            </Collapsible.Root>
        </div>
    {:else if availability.kind === "local"}
        <p class="text-sm text-muted-foreground">{availability.message}</p>
    {:else if availability.kind === "ready"}
        <ManagedAllowance
            catalog={managed.catalog}
            showRuns
            review={reviewingHolds && managed.tab === "runs"}
        />
    {/if}
{/snippet}

{#if uploading && editor}
    <h1 class="sr-only">Training</h1>
    <div bind:this={editorRoot} tabindex="-1" class="outline-none">
        <UploadTrainer
            draftTarget={editor.draft}
            initialOrders={editor.sample}
            close={closeUpload}
        />
    </div>
{/if}
<div class={uploading ? "hidden" : "flex flex-col gap-4"}>
    <PageHeading title="Training" {actions} />
    {#if !uploading && page.url.hash?.startsWith("#review=") && page.url.searchParams.get("workspace") === studio.workspaceId && studio.connected && (studio.workspace?.workspace_role === "admin" || studio.workspace?.workspace_role === "operator")}
        {#key [studio.epoch, studio.workspaceId, page.url.hash].join("/")}
            <McpReview fragment={page.url.hash} />
        {/key}
    {/if}
    {#if studio.connected && studio.workspace && !managed.catalog?.local_lora}
        {#key [studio.epoch, studio.workspaceId].join("/")}
            <CustomerCompute />
        {/key}
    {/if}
    <Tabs.Root
        bind:value={() => managed.tab, (value) => selectTab(value)}
        class="gap-3"
    >
        <div class="flex flex-wrap items-center justify-between gap-3 border-b">
            <Tabs.List variant="line" aria-label="Training views">
                <Tabs.Trigger value="runs">
                    Runs
                    {#if !managed.catalog?.local_lora}
                        <Badge variant="secondary">
                            {managed.items.length}
                        </Badge>
                    {/if}
                </Tabs.Trigger>
                <Tabs.Trigger value="recorded">
                    Recorded
                    <Badge variant="secondary">
                        {studio.trainingRecords?.items.length ?? 0}
                    </Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="drafts">
                    Drafts
                    <Badge variant="secondary">
                        {studio.trainingDrafts.items.length}
                    </Badge>
                </Tabs.Trigger>
            </Tabs.List>
        </div>

        <Tabs.Content value="runs" class="flex flex-col gap-3">
            {#if studio.connected && managed.catalog?.local_lora}
                {#key studio.epoch}
                    <LocalLora />
                {/key}
            {/if}
            <div class="flex flex-wrap items-center justify-between gap-1">
                {#if managed.catalog?.local_lora && availability.kind === "local"}
                    <h2 class="text-base font-semibold tracking-tight">
                        CPU runs
                    </h2>
                {:else}
                    <div class="min-w-0 flex-1">
                        {@render availabilityNotice()}
                    </div>
                {/if}
                <div class="ml-auto flex items-center gap-1">
                    <span class="text-xs text-muted-foreground max-sm:sr-only">
                        {managedCheckedTime(managed.checkedAt)}
                    </span>
                    <ActionButton
                        variant="ghost"
                        size="icon"
                        aria-label="Refresh training runs"
                        title="Refresh training runs"
                        disabled={waiting || refreshing}
                        action={refreshList}
                    >
                        <RefreshIcon />
                    </ActionButton>
                </div>
            </div>
            <p role="status" class="text-sm text-muted-foreground empty:hidden">
                {listStatus}
            </p>
            {#if !uploading}<PendingSubmission />{/if}
            {#if showFilters}
                <div class="flex flex-wrap items-center gap-2">
                    <div
                        role="group"
                        aria-label="Run status"
                        class="flex gap-1"
                    >
                        {#each statusFilters as [value, label] (value)}
                            <Button
                                variant={managed.filter === value
                                    ? "secondary"
                                    : "ghost"}
                                size="sm"
                                aria-pressed={managed.filter === value}
                                onclick={() => (studio.managed.filter = value)}
                            >
                                {label}
                            </Button>
                        {/each}
                    </div>
                    <label class="sr-only" for="managed-model-filter">
                        Filter by base model
                    </label>
                    <NativeSelect
                        id="managed-model-filter"
                        size="sm"
                        bind:value={studio.managed.model}
                    >
                        <NativeSelectOption value="">
                            All base models
                        </NativeSelectOption>
                        {#each models as model (model)}
                            <NativeSelectOption value={model}>
                                {model}
                            </NativeSelectOption>
                        {/each}
                    </NativeSelect>
                    <div class="w-full sm:w-64">
                        <FilterInput placeholder="Search runs" />
                    </div>
                </div>{/if}
            {#if !showFilters}
                {#if managed.catalog?.local_lora && !managed.error && !managed.pending}
                    <div
                        class="flex flex-wrap items-center justify-between gap-2 rounded-lg border p-4 text-sm"
                    >
                        {#if studio.workspace?.workspace_role === "viewer"}
                            <p>No CPU runs yet.</p>
                        {:else}
                            <p>Try the small CPU model with a sample CSV.</p>
                            <Button
                                variant="outline"
                                size="sm"
                                onclick={(event) =>
                                    void openUpload(event.currentTarget, true)}
                            >
                                Try a sample CSV
                            </Button>
                        {/if}
                    </div>
                {:else if !managed.error && !managed.pending}
                    <section
                        aria-labelledby="no-runs"
                        class="mx-auto flex w-full max-w-lg flex-col items-center gap-2 py-10 text-center sm:py-16"
                    >
                        <FieldDrawing kind="training" />
                        <h2
                            id="no-runs"
                            class="text-xl leading-snug font-medium tracking-tight"
                        >
                            No training runs yet
                        </h2>
                        {#if studio.workspace?.workspace_role !== "viewer"}
                            <p
                                class="max-w-sm text-sm leading-relaxed text-muted-foreground"
                            >
                                {managed.catalog?.available
                                    ? "Choose a dataset or review a sample file."
                                    : managed.catalog?.customer_setup_only
                                      ? "Save examples and build evals while training is off."
                                      : "You can review a file before connecting compute."}
                            </p>
                            <Button
                                class="mt-2 min-h-9 rounded-md px-4"
                                variant="outline"
                                onclick={(event) =>
                                    void openUpload(event.currentTarget, true)}
                            >
                                Try a sample CSV
                            </Button>
                        {/if}
                    </section>
                {/if}
            {:else}
                <Card.Root size="sm">
                    <Card.Content>
                        {#if runs.length}
                            <RunTable {runs} />
                        {:else if lookupId}
                            {@const id = lookupId}
                            <EmptyState
                                title="No match in this list"
                                description="Check the full run ID in this workspace."
                            >
                                {#snippet action()}
                                    <Button
                                        size="sm"
                                        variant="outline"
                                        onclick={() =>
                                            openManagedRun(studio, { id })}
                                    >
                                        Look up run by ID
                                    </Button>
                                {/snippet}
                            </EmptyState>
                        {:else}
                            <EmptyState
                                title="No matching runs"
                                description="Try a different filter."
                            />
                        {/if}
                    </Card.Content>
                </Card.Root>
                <div
                    role="status"
                    class="flex flex-wrap items-center gap-1 text-sm text-muted-foreground"
                >
                    <span>{summary.text}</span>
                    {#if summary.filtered}
                        <Button
                            variant="link"
                            size="sm"
                            class="h-auto px-0"
                            onclick={() => clearManagedFilters(studio)}
                        >
                            Clear filters
                        </Button>
                    {/if}
                </div>
            {/if}
        </Tabs.Content>

        <Tabs.Content value="recorded">
            {#if !uploading}<PendingSubmission />{/if}
            <RecordsPanel />
        </Tabs.Content>

        <Tabs.Content value="drafts" class="flex flex-col gap-3">
            {#if !hasTrialDrafts || availability.kind !== "setup"}
                {@render availabilityNotice()}
            {/if}
            {#if !uploading}<PendingSubmission />{/if}
            <div class="w-full sm:w-64">
                <FilterInput placeholder="Search drafts" />
            </div>
            <DraftsPanel />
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
                    Advanced job plans
                </Collapsible.Trigger>
                <Collapsible.Content class="flex flex-col gap-3 pt-2">
                    <div>
                        <ActionButton
                            variant="outline"
                            action={() =>
                                openNewPlan(studio, { kind: "training" })}
                        >
                            New job plan
                        </ActionButton>
                    </div>
                    <PlanTable plans={trainingPlans} createKind="training" />
                    <Collapsible.Root>
                        <Collapsible.Trigger
                            class={cn(
                                buttonVariants({
                                    variant: "ghost",
                                    size: "sm",
                                }),
                                "group/methods -ml-2.5",
                            )}
                        >
                            <ChevronRightIcon
                                data-icon="inline-start"
                                class="transition-transform group-data-[state=open]/methods:rotate-90"
                            />
                            Training methods
                        </Collapsible.Trigger>
                        <Collapsible.Content>
                            <ul
                                aria-label="Training methods"
                                class="grid gap-2 sm:grid-cols-2"
                            >
                                {#each trainingMethodOptions as option (option.method)}
                                    <li
                                        class="flex flex-col gap-1 rounded-lg border p-3"
                                    >
                                        <small
                                            class="text-xs font-medium text-muted-foreground"
                                        >
                                            {option.kicker}
                                        </small>
                                        <div class="flex items-center gap-2">
                                            <strong>{option.short}</strong>
                                            <Badge variant="outline">
                                                {option.badge}
                                            </Badge>
                                        </div>
                                        <p
                                            class="text-sm text-muted-foreground"
                                        >
                                            {option.text}
                                        </p>
                                    </li>
                                {/each}
                            </ul>
                        </Collapsible.Content>
                    </Collapsible.Root>
                </Collapsible.Content>
            </Collapsible.Root>
        </Tabs.Content>
    </Tabs.Root>
</div>
