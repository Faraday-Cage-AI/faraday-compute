<script lang="ts">
    import ArrowRightIcon from "@lucide/svelte/icons/arrow-right";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import { resolve } from "$app/paths";
    import { goto } from "$app/navigation";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import Panel from "#lib/components/studio/panel.svelte";
    import StatCard from "#lib/components/studio/stat-card.svelte";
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
    import { openNewLearningDraft } from "#lib/features/training/open.ts";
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

    const quickActions = [
        {
            href: resolve("/(app)/data"),
            icon: pageIcons.data,
            title: "Prepare data",
            description: "Import examples or reviewed work",
        },
        {
            href: resolve("/(app)/training"),
            icon: pageIcons.training,
            title: "Train a model",
            description: "Resume a draft or start a run",
        },
        {
            href: resolve("/(app)/inference"),
            icon: pageIcons.inference,
            title: "Try inference",
            description: "Send a prompt or use the API",
        },
    ];

    async function browseRecorded() {
        studio.managed.tab = "recorded";
        await goto(resolve("/(app)/training"));
    }
</script>

{#snippet actions()}
    <Button onclick={() => openImport(studio)}>Add training data</Button>
{/snippet}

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

<div class="flex flex-col gap-6">
    <PageHeading title="Overview" {actions} />

    <section
        aria-label="Workspace summary"
        class="grid grid-cols-2 gap-3 lg:grid-cols-4"
    >
        {#each stats as stat, index (stat.label)}
            <StatCard
                label={stat.label}
                value={stat.value}
                note={stat.note}
                icon={statIcons[index]}
            />
        {/each}
    </section>

    <nav aria-label="Quick actions" class="grid gap-3 md:grid-cols-3">
        {#each quickActions as action (action.href)}
            {@const Icon = action.icon}
            <a
                href={action.href}
                class="group/quick flex items-center gap-3 rounded-xl border bg-card p-4 text-card-foreground transition-colors outline-none hover:bg-muted/50 focus-visible:ring-3 focus-visible:ring-ring/50"
            >
                <span
                    aria-hidden="true"
                    class="flex size-8 shrink-0 items-center justify-center rounded-md border bg-muted text-muted-foreground"
                >
                    <Icon class="size-4" />
                </span>
                <span class="flex min-w-0 flex-col">
                    <strong class="text-sm font-medium">{action.title}</strong>
                    <small class="text-xs text-muted-foreground">
                        {action.description}
                    </small>
                </span>
                <ArrowRightIcon
                    aria-hidden="true"
                    class="ml-auto size-4 shrink-0 text-muted-foreground"
                />
            </a>
        {/each}
    </nav>

    {#if recorded.length}
        <Panel title="Recorded cloud training" action={viewRecorded}>
            <RecentRecords records={recorded} />
        </Panel>
    {/if}

    <div
        class="grid items-start gap-4 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]"
    >
        <Panel title={trainingPanelTitle(studio)} action={viewTraining}>
            {#if runs.length}
                <RecentRuns {runs} />
            {:else if studio.trainingDrafts.items.length}
                <DraftsPanel />
            {:else}
                <EmptyState
                    icon={pageIcons.training}
                    title="Start your first model"
                    description="Add examples, choose a base model and set a budget."
                >
                    {#snippet action()}
                        <Button onclick={() => openNewLearningDraft(studio)}>
                            <PlusIcon data-icon="inline-start" />
                            New draft
                        </Button>
                    {/snippet}
                </EmptyState>
            {/if}
        </Panel>

        <div class="flex flex-col gap-4">
            <Panel title="Workspace status">
                <div class="flex flex-col gap-3">
                    <dl class="flex flex-col gap-2 text-sm">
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
                    <div class="flex flex-wrap gap-2">
                        <Button
                            variant="outline"
                            size="sm"
                            href={resolve("/(app)/deployment")}
                        >
                            Training setup
                        </Button>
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
            <Panel title="Evaluate before release">
                <div class="flex flex-col items-start gap-3">
                    <p class="text-xs text-muted-foreground">
                        Compare task completion, latency and cost on the same
                        held-out examples.
                    </p>
                    <Button
                        variant="outline"
                        size="sm"
                        href={resolve("/(app)/evals")}
                    >
                        Compare models
                    </Button>
                </div>
            </Panel>
        </div>
    </div>
</div>
