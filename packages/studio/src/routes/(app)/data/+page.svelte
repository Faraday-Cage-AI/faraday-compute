<script lang="ts">
    import { resolve } from "$app/paths";
    import DatabaseIcon from "@lucide/svelte/icons/database";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import FilterInput from "#lib/components/studio/filter-input.svelte";
    import PageHeading from "#lib/components/studio/page-heading.svelte";
    import UploadTrainer from "#lib/features/data/upload-trainer.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import { Badge } from "#lib/components/ui/badge/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import * as Tabs from "#lib/components/ui/tabs/index.js";
    import {
        loadSampleData,
        openBuild,
        openImport,
    } from "#lib/features/data/forms.svelte.ts";
    import {
        artifactsOf,
        clearDataFilters,
        dataProjects,
        matchingData,
        metricLabel,
        recordTotal,
        selectDataTab,
        sourceTypeLabel,
        splitCounts,
    } from "#lib/features/data/logic.ts";
    import { openArtifact } from "#lib/features/data/open.ts";
    import type { DataArtifact } from "#lib/features/data/types.ts";
    import { short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    let uploading = $state(false);
    let generate = $state(false);
    const projectId = $props.id();

    const tab = $derived(
        studio.dataTab === "datasets" ? "datasets" : "snapshots",
    );
    const datasets = $derived(tab === "datasets");
    const snapshotCount = $derived(
        artifactsOf(studio.workspace, "snapshots").length,
    );
    const datasetCount = $derived(
        artifactsOf(studio.workspace, "datasets").length,
    );
    const total = $derived(datasets ? datasetCount : snapshotCount);
    const project = $derived(studio.consoleLists.data.project);
    const projects = $derived(dataProjects(studio.workspace, project));
    const items = $derived(
        matchingData(studio.workspace, tab, studio.filter, project),
    );
    const filtering = $derived(Boolean(studio.filter || project));
    const noun = $derived(datasets ? "dataset" : "source");
    const emptyWorkspace = $derived(!snapshotCount && !datasetCount);

    function versionName(artifact: DataArtifact) {
        const label = artifact.name || "";
        if (artifact.training_variants)
            return (
                label +
                " · +" +
                artifact.training_variants.added +
                " training examples"
            );
        if (artifact.training_review)
            return label + " · Review " + artifact.training_review.version;
        return label;
    }

    function open(artifact: DataArtifact) {
        openArtifact(studio, {
            kind: artifact.kind,
            id: artifact.id,
            name: artifact.name,
        });
    }

    function create() {
        if (datasets) openBuild(studio);
        else openImport(studio);
    }
</script>

{#snippet actions()}
    <Button variant="default" onclick={() => (uploading = true)}>
        Upload and train
    </Button>
    <Button
        variant="outline"
        disabled={studio.workspace?.workspace_role === "viewer"}
        onclick={() => {
            generate = true;
            uploading = true;
        }}
    >
        Generate data
    </Button>
    {#if !emptyWorkspace}
        <ActionButton variant="ghost" action={() => loadSampleData(studio)}>
            Load sample
        </ActionButton>
    {/if}
    {#if total}
        <Button variant="outline" onclick={create}>
            <PlusIcon data-icon="inline-start" />
            {datasets ? "Build dataset" : "Import source"}
        </Button>
    {/if}
{/snippet}

{#snippet list()}
    <Card.Root size="sm" class={!total ? "ring-0" : undefined}>
        <Card.Content>
            {#if items.length}
                <Table.Root data-stacked>
                    <Table.Header>
                        <Table.Row>
                            <Table.Head>Name</Table.Head>
                            <Table.Head>
                                {datasets ? "Train / dev / test" : "Type"}
                            </Table.Head>
                            <Table.Head>
                                {datasets ? "Metric" : "Records"}
                            </Table.Head>
                            <Table.Head>Origin</Table.Head>
                            <Table.Head>
                                <span class="sr-only">Actions</span>
                            </Table.Head>
                        </Table.Row>
                    </Table.Header>
                    <Table.Body>
                        {#each items as artifact (artifact.id)}
                            <Table.Row>
                                <Table.Cell data-wide>
                                    <div class="flex flex-col items-start">
                                        <Button
                                            variant="link"
                                            class="h-auto p-0"
                                            onclick={() => open(artifact)}
                                        >
                                            {versionName(artifact)}
                                        </Button>
                                        <small
                                            class="text-xs text-muted-foreground"
                                        >
                                            {artifact.project ?? ""} ·
                                            <span class="font-mono">
                                                {short(artifact.id)}
                                            </span>
                                        </small>
                                    </div>
                                </Table.Cell>
                                <Table.Cell
                                    data-label={datasets
                                        ? "Train / dev / test"
                                        : "Type"}
                                >
                                    {datasets
                                        ? splitCounts(artifact.counts)
                                        : sourceTypeLabel(artifact.source_kind)}
                                </Table.Cell>
                                <Table.Cell
                                    data-label={datasets ? "Metric" : "Records"}
                                >
                                    {datasets
                                        ? metricLabel(artifact.metric)
                                        : recordTotal(artifact.counts)}
                                </Table.Cell>
                                <Table.Cell data-label="Origin">
                                    <StatusBadge
                                        status={artifact.evidence_kind}
                                    />
                                </Table.Cell>
                                <Table.Cell class="text-right">
                                    <Button
                                        variant="ghost"
                                        size="sm"
                                        aria-label="Open {versionName(
                                            artifact,
                                        )}"
                                        onclick={() => open(artifact)}
                                    >
                                        Open
                                    </Button>
                                </Table.Cell>
                            </Table.Row>
                        {/each}
                    </Table.Body>
                </Table.Root>
            {:else if total}
                <EmptyState
                    icon={DatabaseIcon}
                    title="No matching records"
                    description="Try a different filter."
                />
            {:else}
                <EmptyState
                    artwork="files"
                    title={datasets ? "No datasets yet" : "No sources yet"}
                    description={datasets
                        ? "Select source snapshots and map the fields to create a dataset."
                        : "Import a CSV or JSONL export, or load the sample dataset."}
                >
                    {#snippet action()}
                        <div class="flex flex-wrap justify-center gap-2">
                            <Button
                                class="bg-foreground text-background hover:bg-foreground/85"
                                onclick={create}
                            >
                                {datasets ? "Build dataset" : "Import source"}
                            </Button>
                            {#if emptyWorkspace}
                                <ActionButton
                                    variant="outline"
                                    action={() => loadSampleData(studio)}
                                >
                                    Load sample
                                </ActionButton>
                            {/if}
                        </div>
                    {/snippet}
                </EmptyState>
            {/if}
        </Card.Content>
    </Card.Root>
{/snippet}

{#if uploading}
    <h1 class="sr-only">Data</h1>
    {#key studio.epoch}
        <UploadTrainer
            {generate}
            close={() => {
                uploading = false;
                generate = false;
            }}
        />
    {/key}
{/if}
<div class={uploading ? "hidden" : "flex flex-col gap-4"}>
    <PageHeading title="Data" {actions} />
    <Tabs.Root
        bind:value={() => tab, (value) => selectDataTab(studio, value)}
        class="gap-3"
    >
        <div
            class="flex flex-wrap items-center justify-between gap-3 border-b max-sm:pb-2"
        >
            <Tabs.List variant="line" aria-label="Data views">
                <Tabs.Trigger value="snapshots">
                    Sources
                    <Badge variant="secondary">{snapshotCount}</Badge>
                </Tabs.Trigger>
                <Tabs.Trigger value="datasets">
                    Datasets
                    <Badge variant="secondary">{datasetCount}</Badge>
                </Tabs.Trigger>
            </Tabs.List>
            {#if !emptyWorkspace || filtering}<div
                    class="flex w-full flex-wrap gap-2 sm:w-auto"
                >
                    <div class="min-w-0 flex-1 sm:w-64 sm:flex-none">
                        <FilterInput
                            placeholder={datasets
                                ? "Search datasets"
                                : "Search sources"}
                        />
                    </div>
                    <label class="sr-only" for={projectId}>
                        Filter by project
                    </label>
                    <NativeSelect.Root
                        id={projectId}
                        class="w-full sm:w-48"
                        bind:value={studio.consoleLists.data.project}
                    >
                        <NativeSelect.Option value="">
                            All projects
                        </NativeSelect.Option>
                        {#each projects as name (name)}
                            <NativeSelect.Option value={name}>
                                {name}
                            </NativeSelect.Option>
                        {/each}
                    </NativeSelect.Root>
                </div>{/if}
        </div>
        <Tabs.Content value="snapshots">
            {#if tab === "snapshots"}{@render list()}{/if}
        </Tabs.Content>
        <Tabs.Content value="datasets">
            {#if tab === "datasets"}{@render list()}{/if}
        </Tabs.Content>
    </Tabs.Root>
    <div class="flex items-center justify-between gap-3 border-t pt-3">
        <div
            role="status"
            class="flex flex-wrap items-center gap-2 text-sm text-muted-foreground"
        >
            <span>
                {items.length}
                {noun}{items.length === 1 ? "" : "s"}{filtering
                    ? ` of ${total}`
                    : ""}
            </span>
            {#if filtering}
                <Button
                    variant="link"
                    size="sm"
                    class="h-auto p-0"
                    onclick={() => clearDataFilters(studio)}
                >
                    Clear filters
                </Button>
            {/if}
        </div>
        <Button
            variant="ghost"
            size="sm"
            class="text-muted-foreground"
            href={resolve("/(app)/developer")}
        >
            Connector commands
        </Button>
    </div>
</div>
