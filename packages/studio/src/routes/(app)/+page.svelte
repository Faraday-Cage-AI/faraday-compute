<script lang="ts">
    import SettingsIcon from "@lucide/svelte/icons/settings-2";
    import ArrowRightIcon from "@lucide/svelte/icons/arrow-right";
    import { onDestroy, tick } from "svelte";
    import FolderInputIcon from "@lucide/svelte/icons/folder-input";
    import UploadTrainer from "#lib/features/data/upload-trainer.svelte";
    import {
        requestExamples,
        stockRecipe,
        type Generated,
    } from "#lib/features/data/synthetic.ts";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import WorkspaceFolder from "#lib/features/overview/workspace-folder.svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import SheetIcon from "@lucide/svelte/icons/sheet";
    import QuickStart from "#lib/features/overview/quick-start.svelte";
    import { selectInferenceView } from "#lib/features/inference/catalog/catalog.ts";
    import { resolve } from "$app/paths";
    import { goto } from "$app/navigation";
    import Panel from "#lib/components/studio/panel.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { openImport } from "#lib/features/data/forms.svelte.ts";
    import {
        enabledEndpoints,
        overviewStats,
        pendingReviews,
        trainingPanelTitle,
        trainingReadiness,
    } from "#lib/features/overview/overview.ts";
    import RecentRecords from "#lib/features/overview/recent-records.svelte";
    import RecentRuns from "#lib/features/overview/recent-runs.svelte";
    import DraftsPanel from "#lib/features/training/drafts-panel.svelte";
    import { trainingRecordItems } from "#lib/features/training/records.ts";
    import { pageIcons } from "#lib/shell/page-icons.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();

    const stats = $derived(overviewStats(studio));
    const cpuStart = $derived(
        studio.connected &&
            studio.workspace?.eval_suites &&
            studio.workspace.workspace_role !== "viewer" &&
            !studio.managed.error &&
            !studio.managed.pending &&
            !studio.managed.catalog?.project &&
            !studio.managed.items.length,
    );
    const statIcons = [
        pageIcons.data,
        pageIcons.training,
        pageIcons.evals,
        pageIcons.inference,
    ];
    const runs = $derived(studio.managed.items.slice(0, 5));
    const recorded = $derived(
        trainingRecordItems(studio.trainingRecords).slice(0, 5),
    );
    const readiness = $derived(trainingReadiness(studio.managed));

    const destinations = [
        { label: "Prepare data", route: "/(app)/data" },
        { label: "Train a model", route: "/(app)/training" },
        { label: "Evaluation reports", route: "/(app)/evals" },
        { label: "Try inference", route: "/(app)/inference" },
    ] as const;
    let editor = $state.raw<{
        epoch: number;
        stock?: Generated;
        file?: File;
    } | null>(null);
    let target = $state<HTMLElement>();
    let home = $state<HTMLElement>();
    let revision = 0;
    onDestroy(() => {
        revision++;
    });
    let dragging = $state<number>();
    function acceptsDrop() {
        return (
            studio.connected &&
            studio.workspace &&
            studio.workspace.workspace_role !== "viewer" &&
            !studio.managed.pending &&
            editor?.epoch !== studio.epoch &&
            !document.querySelector('[role="dialog"],[role="alertdialog"]')
        );
    }
    function drag(event: DragEvent) {
        if (!event.dataTransfer?.types.includes("Files") || !acceptsDrop())
            return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "copy";
        dragging = studio.epoch;
    }
    function drop(event: DragEvent) {
        const epoch = dragging;
        dragging = undefined;
        if (epoch === undefined) return;
        event.preventDefault();
        if (epoch !== studio.epoch || !acceptsDrop()) return;
        const files = event.dataTransfer?.files;
        if (files?.length !== 1) {
            studio.notify("Drop one file at a time.", true);
            return;
        }
        void edit(false, files[0]);
    }
    async function edit(sample = false, file?: File) {
        const epoch = studio.epoch,
            token = ++revision;
        const stock = sample
            ? await requestExamples(studio, stockRecipe)
            : undefined;
        if (!studio.connected || epoch !== studio.epoch || token !== revision)
            return;
        editor = { epoch, stock, file };
        await tick();
        target?.focus({ preventScroll: true });
        window.scrollTo({ top: 0 });
    }

    async function closeEditor() {
        const selector = editor?.stock
            ? '[data-quick="sample"]'
            : '[data-quick="upload"]';
        editor = null;
        await tick();
        (home?.querySelector<HTMLElement>(selector) ?? home)?.focus();
    }

    async function benchmarks() {
        selectInferenceView(studio, "benchmarks");
        await goto(resolve("/(app)/inference"));
    }

    async function browseRecorded() {
        studio.managed.tab = "recorded";
        await goto(resolve("/(app)/training"));
    }
</script>

<svelte:window
    ondragover={drag}
    ondragleave={(event) => {
        if (!event.relatedTarget) dragging = undefined;
    }}
    ondragend={() => (dragging = undefined)}
    onblur={() => (dragging = undefined)}
    ondrop={drop}
/>
{#if dragging !== undefined && dragging === studio.epoch}
    <div
        class="pointer-events-none fixed inset-4 z-50 grid place-content-center gap-3 rounded-2xl border-2 border-dashed border-primary bg-background/95 p-6 text-center"
        role="status"
    >
        <FolderInputIcon class="mx-auto size-10 stroke-[1.25] text-primary" />
        <p class="font-serif text-3xl">Drop a file to review</p>
        <p class="text-muted-foreground">
            CSV, TSV, JSON or JSONL · Up to 1 MiB
        </p>
    </div>
{/if}

{#snippet viewTraining()}
    <Button variant="ghost" size="sm" href={resolve("/(app)/training")}>
        <pageIcons.training
            class="text-muted-foreground"
            data-icon="inline-start"
        />View training
    </Button>
{/snippet}

{#snippet viewRecorded()}
    <Button variant="ghost" size="sm" onclick={browseRecorded}>
        View recorded runs
    </Button>
{/snippet}

{#if editor && editor.epoch === studio.epoch}
    <div
        tabindex="-1"
        bind:this={target}
        class="min-w-0 scroll-mt-4 outline-none"
    >
        <UploadTrainer
            stock={editor.stock}
            initialFile={editor.file}
            generate={!!editor.stock}
            close={closeEditor}
        />
    </div>
{:else}
    <div
        bind:this={home}
        tabindex="-1"
        class="mx-auto grid max-w-[90rem] min-w-0 items-start gap-7 pt-3 lg:grid-cols-[minmax(0,1fr)_20rem] xl:gap-12 xl:px-5 xl:pt-6"
    >
        <div class="flex min-w-0 flex-col gap-9 sm:gap-12">
            <QuickStart
                upload={() => void edit()}
                sample={cpuStart ? () => edit(true) : undefined}
            />
            <div>
                <div
                    class="mb-3 flex flex-wrap items-center justify-between gap-2"
                >
                    <h2 class="text-base font-semibold tracking-tight">
                        Your workspace
                    </h2>
                    <div
                        role="group"
                        aria-label="Overview actions"
                        class="flex flex-wrap items-center gap-2"
                    >
                        {#if studio.workspace?.workspace_role !== "viewer"}
                            <Button
                                variant="ghost"
                                onclick={() => openImport(studio)}
                            >
                                <FolderInputIcon data-icon="inline-start" /> Add training
                                data
                            </Button>
                        {/if}
                        <McpLauncher />
                    </div>
                </div>
                <nav aria-label="Quick actions">
                    <section
                        aria-label="Workspace summary"
                        class="grid grid-cols-2 gap-1 sm:grid-cols-4"
                    >
                        {#each stats as stat, index (stat.label)}
                            {@const Icon = statIcons[index]}
                            {@const action = destinations[index]}
                            <WorkspaceFolder
                                {stat}
                                route={action.route}
                                action={action.label}
                            >
                                <Icon class="size-6 stroke-[1.35]" />
                            </WorkspaceFolder>
                        {/each}
                    </section>
                </nav>
            </div>
            {#if runs.length || studio.trainingDrafts.items.length}
                <Panel title={trainingPanelTitle(studio)} action={viewTraining}>
                    {#if runs.length}
                        <RecentRuns {runs} />
                    {:else}
                        <DraftsPanel />
                    {/if}
                </Panel>
            {/if}
            {#if recorded.length}
                <Panel title="Recorded cloud training" action={viewRecorded}>
                    <RecentRecords records={recorded} />
                </Panel>
            {/if}

            <section
                class="flex flex-wrap items-center justify-between gap-3 border-t pt-5"
            >
                <div>
                    <h2 class="text-base font-semibold tracking-tight">
                        Evaluate before release
                    </h2>
                    <p class="mt-1 max-w-sm text-sm text-muted-foreground">
                        Compare accuracy, latency and cost per correct answer.
                    </p>
                </div>
                <div class="flex flex-wrap items-center gap-x-2 gap-y-1">
                    <Button variant="outline" href={resolve("/(app)/evals")}>
                        Compare models
                    </Button>
                    {#if studio.workspaceId === "home" && studio.workspace?.workspace_role !== "viewer"}
                        <Button variant="ghost" onclick={benchmarks}>
                            Inference benchmarks <ArrowRightIcon
                                data-icon="inline-end"
                            />
                        </Button>
                    {/if}
                </div>
            </section>
        </div>
        <aside
            aria-label="Workspace details"
            class="grid min-w-0 gap-6 sm:grid-cols-2 lg:grid-cols-1"
        >
            <Panel title="Workspace status" class="gap-5 pt-5 shadow-none">
                <div class="flex flex-col gap-4">
                    <dl class="flex flex-col gap-4 text-sm">
                        <div class="flex items-center justify-between gap-3">
                            <dt class="text-muted-foreground">
                                Managed training
                            </dt>
                            <dd>
                                <StatusBadge
                                    status={readiness.status}
                                    tone={readiness.tone}
                                />
                            </dd>
                        </div>
                        <div class="flex items-center justify-between gap-3">
                            <dt class="text-muted-foreground">Inference</dt>
                            <dd>
                                <Badge variant="secondary">
                                    {enabledEndpoints(studio)} enabled
                                </Badge>
                            </dd>
                        </div>
                        <div class="flex items-center justify-between gap-3">
                            <dt class="text-muted-foreground">
                                Pending reviews
                            </dt>
                            <dd class="tabular-nums">
                                {pendingReviews(studio)}
                            </dd>
                        </div>
                    </dl>
                    {#if readiness.hint}
                        <p class="text-xs text-muted-foreground">
                            {readiness.hint}
                        </p>
                    {/if}
                    <div
                        class="-mx-1 flex flex-col items-start border-t pt-2 [&>*]:w-full [&>*]:justify-start"
                    >
                        <Button
                            variant="ghost"
                            size="sm"
                            href={resolve("/(app)/deployment")}
                        >
                            <SettingsIcon
                                class="text-muted-foreground"
                                data-icon="inline-start"
                            />Training setup
                        </Button>
                        {#if !runs.length && !studio.trainingDrafts.items.length}
                            {@render viewTraining()}
                        {/if}
                        <Button
                            variant="ghost"
                            size="sm"
                            href={resolve("/(app)/reviews")}
                        >
                            <pageIcons.reviews
                                class="text-muted-foreground"
                                data-icon="inline-start"
                            />Reviews
                        </Button>
                        <Button
                            variant="ghost"
                            size="sm"
                            href={resolve("/(app)/inference")}
                        >
                            <pageIcons.inference
                                class="text-muted-foreground"
                                data-icon="inline-start"
                            />Open inference
                        </Button>
                    </div>
                </div>
            </Panel>
            {#if studio.workspace?.workspace_role !== "viewer"}
                <section class="flex flex-col items-start gap-3 px-4">
                    <div
                        class="flex w-full items-center gap-2 text-sm font-medium"
                    >
                        <SheetIcon class="size-4 text-primary" />
                        Stock decisions
                        <span
                            class="ml-auto text-xs font-normal text-muted-foreground"
                        >
                            Synthetic
                        </span>
                    </div>
                    <dl class="w-full divide-y text-sm">
                        <div class="flex justify-between gap-2 py-2">
                            <dt>12 available · 8 requested</dt>
                            <dd class="font-mono text-success">ship</dd>
                        </div>
                        <div class="flex justify-between gap-2 py-2">
                            <dt>4 available · 6 requested</dt>
                            <dd class="font-mono text-warning">hold</dd>
                        </div>
                    </dl>
                    {#if cpuStart}
                        <p class="text-xs text-muted-foreground">
                            Use “Try 60 examples” to learn this decision on the
                            workspace CPU.
                        </p>
                    {:else}
                        <ActionButton
                            data-quick="sample"
                            action={() => edit(true)}
                            variant="link"
                            class="h-auto p-0"
                        >
                            Try {stockRecipe.count} examples <ArrowRightIcon
                                data-icon="inline-end"
                            />
                        </ActionButton>
                        <p class="text-xs text-muted-foreground">
                            No GPU needed
                        </p>
                    {/if}
                </section>
            {/if}
        </aside>
    </div>
{/if}
