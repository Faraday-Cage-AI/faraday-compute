<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import { loadArtifact } from "#lib/features/data/artifact.ts";
    import DatasetComparison from "#lib/features/data/dataset-comparison.svelte";
    import DatasetHistory from "#lib/features/data/dataset-history.svelte";
    import { dataFilterText, metricLabel } from "#lib/features/data/logic.ts";
    import { openArtifact } from "#lib/features/data/open.ts";
    import type { DataArtifact } from "#lib/features/data/types.ts";
    import SourcePermissionNote from "#lib/features/environments/source-permission-note.svelte";
    import { sourceUseBlocked } from "#lib/features/environments/source-permission.ts";
    import { filtered, short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    let { datasets }: { datasets: DataArtifact[] } = $props();
    const studio = useStudio();
    const matches = $derived(filtered(datasets, dataFilterText, studio.filter));
    let expanded = $state("");

    async function verify(id: string) {
        const manifest = await loadArtifact(studio, { kind: "datasets", id });
        if (manifest.kind !== "datasets" || manifest.id !== id)
            throw new Error("Unexpected dataset version");
        return manifest;
    }
</script>

{#if !datasets.length}
    <EmptyState
        artwork="files"
        title="No saved datasets"
        description="Upload examples or generate data to compare models on the same tasks."
    />
{:else if !matches.length}
    <EmptyState
        title="No matching datasets"
        description="Search by name, project or version."
    />
{:else}
    <Card.Root size="sm">
        <Card.Content class="min-w-0 divide-y">
            {#each matches as dataset (dataset.id)}
                {@const open = expanded === dataset.id}
                <div class="min-w-0">
                    <button
                        type="button"
                        aria-expanded={open}
                        class="group flex w-full items-center gap-3 rounded-sm py-3 text-left text-sm focus-visible:ring-2 focus-visible:ring-ring"
                        onclick={() => (expanded = open ? "" : dataset.id)}
                    >
                        <ChevronRightIcon
                            aria-hidden="true"
                            class="size-4 shrink-0 text-muted-foreground group-aria-expanded:rotate-90"
                        />
                        <span class="flex min-w-0 flex-1 flex-col gap-1">
                            <span
                                class="font-medium wrap-anywhere group-hover:text-primary"
                            >
                                {dataset.name || "Dataset"}
                            </span>
                            <span
                                class="text-xs wrap-anywhere text-muted-foreground"
                            >
                                {dataset.project
                                    ? dataset.project + " · "
                                    : ""}<span title={dataset.id}>
                                    {short(dataset.id)}
                                </span>
                                {#if dataset.metric}
                                    · {metricLabel(dataset.metric)}{/if}
                            </span>
                        </span>
                        <span
                            class="flex shrink-0 flex-col items-end gap-1 text-xs text-muted-foreground tabular-nums"
                        >
                            <span>{dataset.counts?.dev ?? "—"} dev</span>
                            <span>{dataset.counts?.test ?? "—"} held out</span>
                        </span>
                        <span class="text-primary max-sm:sr-only">
                            {open ? "Hide results" : "View results"}
                        </span>
                    </button>
                    {#if open}
                        <div class="min-w-0 pb-4">
                            {#await verify(expanded)}
                                <p
                                    role="status"
                                    class="text-sm text-muted-foreground"
                                >
                                    Checking dataset…
                                </p>
                            {:then manifest}
                                {#if sourceUseBlocked(manifest.source_eligibility)}
                                    <SourcePermissionNote
                                        status={manifest.source_eligibility}
                                    />
                                {:else}
                                    <DatasetHistory dataset={manifest.id} />
                                    {#if studio.workspace?.workspace_role !== "viewer"}
                                        <DatasetComparison
                                            dataset={manifest.id}
                                        />
                                    {/if}
                                {/if}
                                <Button
                                    size="sm"
                                    variant="link"
                                    class="mt-2 px-0"
                                    onclick={() =>
                                        openArtifact(studio, dataset)}
                                >
                                    View dataset
                                </Button>
                            {:catch}
                                <p
                                    role="alert"
                                    class="text-sm text-destructive"
                                >
                                    Couldn’t verify this version. Reopen it to
                                    try again.
                                </p>
                            {/await}
                        </div>
                    {/if}
                </div>
            {/each}
        </Card.Content>
    </Card.Root>
{/if}
{#if studio.workspace?.truncated}
    <p class="pt-2 text-sm text-muted-foreground">
        Only loaded versions are shown.
    </p>
{/if}
