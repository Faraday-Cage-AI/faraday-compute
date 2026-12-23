<script lang="ts">
    import SettingsIcon from "@lucide/svelte/icons/settings-2";
    import ChartIcon from "@lucide/svelte/icons/chart-no-axes-combined";
    import ChevronDown from "@lucide/svelte/icons/chevron-down";
    import { onDestroy, tick } from "svelte";
    import FolderInputIcon from "@lucide/svelte/icons/folder-input";
    import {
        droppedSource,
        type DropSource,
    } from "#lib/features/data/erp-files.ts";
    import UploadTrainer from "#lib/features/data/upload-trainer.svelte";
    import {
        requestExamples,
        thresholdRecipe,
        type Generated,
    } from "#lib/features/data/synthetic.ts";
    import McpLauncher from "#lib/features/developer/mcp-launcher.svelte";
    import WorkspaceLink from "#lib/features/overview/workspace-link.svelte";
    import Samples from "#lib/features/overview/samples.svelte";
    import LayoutGrid from "@lucide/svelte/icons/layout-grid";
    import List from "@lucide/svelte/icons/list";
    import ChevronRight from "@lucide/svelte/icons/chevron-right";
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
    import RunTable from "#lib/features/training/run-table.svelte";
    import DraftsPanel from "#lib/features/training/drafts-panel.svelte";
    import { trainingRecordItems } from "#lib/features/training/records.ts";
    import PageIcon from "#lib/shell/page-icon.svelte";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();

    const stats = $derived(overviewStats(studio));
    const runs = $derived(studio.managed.items.slice(0, 5));
    const recorded = $derived(
        trainingRecordItems(studio.trainingRecords).slice(0, 5),
    );
    const viewer = $derived(studio.workspace?.workspace_role === "viewer");
    const emptyWorkspace = $derived(
        !viewer &&
            !studio.managed.pending &&
            !runs.length &&
            !recorded.length &&
            !studio.trainingDrafts.items.length &&
            !studio.endpoints.length &&
            stats[0].value === "0",
    );
    let previewChoice = $state<{ epoch: number; open: boolean }>();
    let excludedEpoch = $state<number>();
    const preview = $derived(
        previewChoice?.epoch === studio.epoch ? previewChoice.open : false,
    );
    function togglePreview() {
        previewChoice = { epoch: studio.epoch, open: !preview };
    }
    const readiness = $derived(trainingReadiness(studio.managed));

    const destinations = [
        { label: "Prepare data", route: "/(app)/data" },
        { label: "Train a model", route: "/(app)/training" },
        { label: "Evaluation reports", route: "/(app)/evals" },
        { label: "Try inference", route: "/(app)/inference" },
    ] as const;
    type Start = "paste" | "upload" | "sample" | "orders" | "generate";
    let editor = $state.raw<{
        start: Start;
        picker: boolean;
        epoch: number;
        exampleBatch?: Generated;
        file?: DropSource;
        repair?: number;
    } | null>(null);
    let target = $state<HTMLElement>();
    let home = $state<HTMLElement>();
    let expanded = $state(false);
    const problem = $derived(!!studio.managed.error);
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
        const file = event.dataTransfer && droppedSource(event.dataTransfer);
        if (!file) {
            studio.notify("Drop one file at a time.", true);
            return;
        }
        void edit("upload", { file });
    }
    async function edit(
        start: Start = "upload",
        {
            file,
            picker = false,
            repair,
        }: { file?: DropSource; picker?: boolean; repair?: number } = {},
    ) {
        const epoch = studio.epoch,
            token = ++revision;
        const exampleBatch =
            start === "sample"
                ? await requestExamples(studio, thresholdRecipe)
                : undefined;
        if (!studio.connected || epoch !== studio.epoch || token !== revision)
            return;
        editor = { epoch, start, exampleBatch, file, picker, repair };
        await tick();
        if (repair !== undefined) {
            const fields = target?.querySelectorAll<HTMLTextAreaElement>(
                "[data-row-repair] textarea",
            );
            if (fields?.length) {
                const field =
                    Array.from(fields).find((input) => !input.value.trim()) ??
                    fields[0];
                field.focus({ preventScroll: true });
                field.scrollIntoView({ block: "center", behavior: "instant" });
                return;
            }
        }
        const focus =
            start === "paste" ? target?.querySelector("textarea") : target;
        (focus ?? target)?.focus({ preventScroll: true });
        window.scrollTo({ top: 0 });
    }

    async function closeEditor() {
        const source = editor?.picker ? "picker" : editor?.start;
        const selector =
            editor?.repair !== undefined
                ? '[data-repair-row="' + editor.repair + '"]'
                : '[data-quick="' + source + '"]';
        editor = null;
        await tick();
        const original = home?.querySelector<HTMLElement>(selector);
        (original?.getClientRects().length
            ? original
            : (home?.querySelector<HTMLElement>('[data-quick="upload"]') ??
              home)
        )?.focus();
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
        <p class="text-3xl font-semibold tracking-tight">
            Drop a file to review
        </p>
        <p class="text-muted-foreground">
            CSV, TSV, JSON or JSONL · Up to 1 MiB · ERP-Bench folder or ZIP
        </p>
    </div>
{/if}

{#snippet examples()}
    <Samples
        {edit}
        {preview}
        toggle={togglePreview}
        bind:excluded={
            () => excludedEpoch === studio.epoch,
            (enabled) => (excludedEpoch = enabled ? studio.epoch : undefined)
        }
    />
{/snippet}

{#snippet viewTraining()}
    <Button variant="ghost" size="sm" href={resolve("/(app)/training")}>
        <PageIcon
            name="training"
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
            exampleBatch={editor.exampleBatch}
            initialFile={editor.file instanceof File ? editor.file : undefined}
            initialFolder={editor.file instanceof File
                ? undefined
                : editor.file}
            initialPaste={editor.start === "paste"}
            generate={editor.start === "generate" || !!editor.exampleBatch}
            initialOrders={editor.start === "orders"}
            initialRepair={editor.repair}
            close={closeEditor}
        />
    </div>
{:else}
    <div
        bind:this={home}
        tabindex="-1"
        class="@container mx-auto max-w-[72rem] min-w-0 pt-1 outline-none sm:pt-3"
    >
        <div class="flex min-w-0 flex-col gap-7 sm:gap-8">
            <QuickStart
                upload={() => void edit()}
                paste={() => void edit("paste")}
                choose={(file) => void edit("upload", { file, picker: true })}
            />
            {#if emptyWorkspace}
                {@render examples()}
            {/if}
            <div>
                <div
                    class="mb-2 flex flex-wrap items-center justify-between gap-2"
                >
                    <h2 class="text-[1.08rem] font-medium tracking-[-.015em]">
                        Workspace
                    </h2>
                    <div
                        class="flex items-center gap-1 rounded-lg bg-muted p-0.5"
                        role="group"
                        aria-label="Workspace layout"
                    >
                        <Button
                            size="icon-sm"
                            variant="ghost"
                            aria-label="Grid view"
                            aria-pressed={!studio.workspaceList}
                            class="h-7 w-8 rounded-md text-muted-foreground aria-pressed:bg-background aria-pressed:text-foreground aria-pressed:shadow-xs"
                            onclick={() => (studio.workspaceList = false)}
                        >
                            <LayoutGrid />
                        </Button>
                        <Button
                            size="icon-sm"
                            variant="ghost"
                            aria-label="List view"
                            aria-pressed={studio.workspaceList}
                            class="h-7 w-8 rounded-md text-muted-foreground aria-pressed:bg-background aria-pressed:text-foreground aria-pressed:shadow-xs"
                            onclick={() => (studio.workspaceList = true)}
                        >
                            <List />
                        </Button>
                    </div>
                </div>
                <nav aria-label="Quick actions">
                    <section
                        aria-label="Workspace summary"
                        class={studio.workspaceList
                            ? "divide-y border-y"
                            : "grid grid-cols-2 gap-x-2 gap-y-1 @min-[44rem]:grid-cols-[repeat(4,minmax(max-content,1fr))]"}
                    >
                        {#each stats as stat, index (stat.label)}
                            {@const action = destinations[index]}
                            <WorkspaceLink
                                {stat}
                                list={studio.workspaceList}
                                route={action.route}
                                action={action.label}
                            />
                        {/each}
                    </section>
                </nav>
            </div>
            {#if runs.length || studio.trainingDrafts.items.length}
                <Panel title={trainingPanelTitle(studio)} action={viewTraining}>
                    {#if runs.length}
                        <RunTable {runs} />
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
            {#if !viewer && !emptyWorkspace}
                {@render examples()}
            {/if}
        </div>

        <aside aria-label="Workspace details" class="mt-4 border-t pt-3">
            <div
                class="flex flex-wrap items-center justify-between gap-2 text-muted-foreground"
            >
                <Button
                    aria-expanded={expanded || problem}
                    aria-controls="workspace-settings"
                    aria-label={pendingReviews(studio)
                        ? "Workspace details · " +
                          pendingReviews(studio) +
                          " pending"
                        : "Workspace details"}
                    variant="ghost"
                    size="sm"
                    class="-ml-2 max-sm:gap-1 max-sm:px-1"
                    onclick={() => (expanded = !expanded)}
                    disabled={problem}
                >
                    <SettingsIcon data-icon="inline-start" /><span
                        class="max-sm:hidden"
                    >
                        Workspace details
                    </span><span class="sm:hidden">Details</span>
                    {#if pendingReviews(studio)}
                        <Badge variant="secondary">
                            {pendingReviews(studio)} pending
                        </Badge>
                    {/if}
                    <ChevronDown
                        class={[
                            "size-3.5 motion-safe:transition-transform",
                            (expanded || problem) && "rotate-180",
                        ]}
                    />
                </Button>
                <div class="flex items-center gap-1">
                    {#if studio.workspaceId === "home" && studio.workspace?.workspace_role !== "viewer"}
                        <Button
                            aria-label="Inference benchmarks"
                            variant="ghost"
                            size="sm"
                            onclick={benchmarks}
                        >
                            <ChartIcon data-icon="inline-start" />Benchmarks
                        </Button>
                    {/if}
                    <McpLauncher quiet />
                </div>
            </div>
            <div
                id="workspace-settings"
                hidden={!expanded && !problem}
                class="pt-3"
            >
                <Panel
                    title="Workspace status"
                    class="gap-1 border-0 bg-muted/60 shadow-none ring-0"
                >
                    <dl
                        class="grid gap-x-8 divide-y text-sm sm:grid-cols-3 sm:divide-none"
                    >
                        <div
                            class="relative flex items-center justify-between gap-2 py-3 pr-5"
                        >
                            <dt>
                                <a
                                    href={resolve("/(app)/deployment")}
                                    aria-label="Managed training setup"
                                    class="group flex items-center gap-2 after:absolute after:inset-0 hover:text-primary"
                                >
                                    <SettingsIcon
                                        class="size-4 text-muted-foreground"
                                    />Managed training
                                    <ChevronRight
                                        class="absolute right-0 size-3.5 text-muted-foreground group-hover:text-primary"
                                    />
                                </a>
                            </dt>
                            <dd>
                                <StatusBadge
                                    status={readiness.status}
                                    tone={readiness.tone}
                                />
                            </dd>
                        </div>
                        <div
                            class="relative flex items-center justify-between gap-2 py-3 pr-5"
                        >
                            <dt>
                                <a
                                    href={resolve("/(app)/inference")}
                                    aria-label="Open inference"
                                    class="group flex items-center gap-2 after:absolute after:inset-0 hover:text-primary"
                                >
                                    <PageIcon
                                        name="inference"
                                        class="size-4 text-muted-foreground"
                                    />Inference
                                    <ChevronRight
                                        class="absolute right-0 size-3.5 text-muted-foreground group-hover:text-primary"
                                    />
                                </a>
                            </dt>
                            <dd>
                                <Badge variant="secondary">
                                    {enabledEndpoints(studio)} enabled
                                </Badge>
                            </dd>
                        </div>
                        <div
                            class="relative flex items-center justify-between gap-2 py-3 pr-5"
                        >
                            <dt>
                                <a
                                    href={resolve("/(app)/reviews")}
                                    aria-label="Pending reviews"
                                    class="group flex items-center gap-2 after:absolute after:inset-0 hover:text-primary"
                                >
                                    <PageIcon
                                        name="reviews"
                                        class="size-4 text-muted-foreground"
                                    />Pending reviews
                                    <ChevronRight
                                        class="absolute right-0 size-3.5 text-muted-foreground group-hover:text-primary"
                                    />
                                </a>
                            </dt>
                            <dd class="tabular-nums">
                                {pendingReviews(studio)}
                            </dd>
                        </div>
                    </dl>
                    {#if readiness.hint}
                        <p
                            class="pt-1 text-xs leading-relaxed text-muted-foreground"
                        >
                            {readiness.hint}
                        </p>
                    {/if}
                    <div
                        role="group"
                        aria-label="Overview actions"
                        class="mt-2 -ml-2 flex flex-wrap gap-1"
                    >
                        {#if studio.workspace?.workspace_role !== "viewer"}
                            <Button
                                variant="ghost"
                                size="sm"
                                onclick={() => openImport(studio)}
                            >
                                <FolderInputIcon data-icon="inline-start" />Add
                                training data
                            </Button>
                        {/if}
                        {#if !runs.length && !studio.trainingDrafts.items.length}
                            {@render viewTraining()}
                        {/if}
                        <Button
                            variant="ghost"
                            size="sm"
                            href={resolve("/(app)/evals")}
                        >
                            <PageIcon
                                name="evals"
                                data-icon="inline-start"
                            />Compare models
                        </Button>
                    </div>
                </Panel>
            </div>
        </aside>
    </div>
{/if}
