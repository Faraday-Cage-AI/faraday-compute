<script lang="ts">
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
        { label: "Prepare data", href: resolve("/(app)/data") },
        { label: "Train a model", href: resolve("/(app)/training") },
        { label: "Evaluation reports", href: resolve("/(app)/evals") },
        { label: "Try inference", href: resolve("/(app)/inference") },
    ];
    let editor = $state.raw<{ epoch: number; stock?: Generated } | null>(null);
    let target = $state<HTMLElement>();
    let revision = 0;
    onDestroy(() => {
        revision++;
    });
    async function edit(sample = false) {
        const epoch = studio.epoch,
            token = ++revision;
        const stock = sample
            ? await requestExamples(studio, stockRecipe)
            : undefined;
        if (!studio.connected || epoch !== studio.epoch || token !== revision)
            return;
        editor = { epoch, stock };
        await tick();
        target?.focus({ preventScroll: true });
        window.scrollTo({ top: 0 });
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

{#snippet viewTraining()}
    <Button variant="ghost" size="sm" href={resolve("/(app)/training")}>
        View training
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
            generate={!!editor.stock}
            close={() => (editor = null)}
        />
    </div>
{:else}
    <div class="flex flex-col gap-5">
        <div class="flex flex-wrap items-center justify-between gap-3">
            <h2
                class="min-w-0 text-lg font-semibold tracking-tight wrap-anywhere"
            >
                {studio.workspace?.workspace_name || studio.workspace?.tenant}
            </h2>
            <div
                role="group"
                aria-label="Overview actions"
                class="flex flex-wrap items-center gap-2"
            >
                {#if studio.workspace?.workspace_role !== "viewer"}
                    <Button variant="ghost" onclick={() => openImport(studio)}>
                        <FolderInputIcon data-icon="inline-start" /> Add training
                        data
                    </Button>
                {/if}
                <McpLauncher />
            </div>
        </div>

        <QuickStart sample={() => edit(true)} upload={() => void edit()} />

        <nav aria-label="Quick actions">
            <section
                aria-label="Workspace summary"
                class="grid grid-cols-2 gap-px overflow-hidden rounded-xl border bg-border lg:grid-cols-4"
            >
                {#each stats as stat, index (stat.label)}
                    {@const Icon = statIcons[index]}
                    {@const action = destinations[index]}
                    <a
                        href={action.href}
                        aria-label={`${action.label} · ${stat.label} ${stat.value} ${stat.note}`}
                        class="group flex min-w-0 flex-col items-start gap-1.5 bg-card p-4 transition-colors outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset"
                    >
                        <span
                            class="flex w-full items-center gap-2 text-sm text-muted-foreground"
                        >
                            <Icon
                                class="size-4 shrink-0"
                            />{stat.label}<ArrowRightIcon
                                aria-hidden="true"
                                class="ml-auto hidden size-3.5 group-hover:text-primary sm:block"
                            />
                        </span>
                        <strong
                            class="text-2xl font-semibold tracking-tight tabular-nums"
                        >
                            {stat.value}
                        </strong>
                        <span class="text-xs text-muted-foreground">
                            {stat.note}
                        </span>
                    </a>
                {/each}
            </section>
        </nav>

        {#if recorded.length}
            <Panel title="Recorded cloud training" action={viewRecorded}>
                <RecentRecords records={recorded} />
            </Panel>
        {/if}

        <div
            class="grid items-start gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]"
        >
            <div class="flex min-w-0 flex-col gap-4">
                {#if runs.length || studio.trainingDrafts.items.length}
                    <Panel
                        title={trainingPanelTitle(studio)}
                        action={viewTraining}
                    >
                        {#if runs.length}
                            <RecentRuns {runs} />
                        {:else}
                            <DraftsPanel />
                        {/if}
                    </Panel>
                {/if}
                <Panel title="Evaluate before release">
                    <p
                        class="mb-4 max-w-lg text-sm leading-relaxed text-muted-foreground"
                    >
                        Compare accuracy, latency and cost per correct answer on
                        the same held-out tasks.
                    </p>
                    <div class="flex flex-wrap gap-2">
                        <Button
                            variant="outline"
                            href={resolve("/(app)/evals")}
                        >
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
                </Panel>
            </div>

            <div class="flex flex-col gap-4">
                <Panel title="Workspace status">
                    <div class="flex flex-col gap-3">
                        <dl class="flex flex-col gap-2 text-sm">
                            <div
                                class="flex items-center justify-between gap-3"
                            >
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
                            <div
                                class="flex items-center justify-between gap-3"
                            >
                                <dt class="text-muted-foreground">Inference</dt>
                                <dd>
                                    <Badge variant="secondary">
                                        {enabledEndpoints(studio)} enabled
                                    </Badge>
                                </dd>
                            </div>
                            <div
                                class="flex items-center justify-between gap-3"
                            >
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
                        <div class="flex flex-wrap gap-2">
                            <Button
                                variant="outline"
                                size="sm"
                                href={resolve("/(app)/deployment")}
                            >
                                Training setup
                            </Button>
                            {#if !runs.length && !studio.trainingDrafts.items.length}
                                {@render viewTraining()}
                            {/if}
                            <Button
                                variant="outline"
                                size="sm"
                                href={resolve("/(app)/reviews")}
                            >
                                Reviews
                            </Button>
                        </div>
                    </div>
                </Panel>
            </div>
        </div>
    </div>
{/if}
