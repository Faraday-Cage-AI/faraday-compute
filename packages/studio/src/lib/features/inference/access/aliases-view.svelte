<!--
    @component
    The model names, a page at a time, with ways to create one or find one by name.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount } from "svelte";
    import PlusIcon from "@lucide/svelte/icons/plus";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import EmptyState from "#lib/components/studio/empty-state.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceAlias } from "../open.ts";
    import type { InferenceAlias } from "../types.ts";
    import {
        aliasStatus,
        aliasTone,
        editInferenceAlias,
        findInferenceAlias,
    } from "./aliases.ts";
    import type { AliasPage } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const epoch = studio.epoch;

    let page = $state<AliasPage | null>(null);
    let items = $state<InferenceAlias[]>([]);
    let error = $state("");

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load(after = "") {
        const next = await studio.api<AliasPage>(
            `/v1/inference/aliases?after=${encodeURIComponent(after)}`,
        );
        if (!current()) return;
        items = after ? [...items, ...next.items] : next.items;
        page = next;
        studio.inferenceAliases = {
            items,
            errors: next.errors,
            next_cursor: next.next_cursor,
        };
    }

    onMount(() => {
        load().catch((reason: unknown) => {
            if (current())
                error =
                    reason instanceof Error ? reason.message : String(reason);
        });
    });
</script>

<div class="flex flex-col gap-4">
    <p class="text-sm">
        Keep one name in your application. Switch its target when a new version
        is ready.
    </p>
    <div class="flex flex-wrap gap-2">
        <ActionButton action={() => editInferenceAlias(studio)}>
            <PlusIcon data-icon="inline-start" />
            Create model name
        </ActionButton>
        <Button variant="outline" onclick={() => findInferenceAlias(studio)}>
            Find by name
        </Button>
    </div>
    {#if error}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>Model names could not be loaded.</Alert.Title>
            <Alert.Description>{error}</Alert.Description>
        </Alert.Root>
    {:else if !page}
        <div class="flex flex-col gap-2" aria-busy="true">
            <Skeleton class="h-12 w-full" />
            <Skeleton class="h-12 w-full" />
        </div>
    {:else}
        {#if page.errors.length}
            <Alert.Root>
                <TriangleAlertIcon />
                <Alert.Title>
                    Some names could not be verified. Refresh before using them.
                </Alert.Title>
            </Alert.Root>
        {/if}
        {#if items.length}
            <ul class="flex flex-col divide-y rounded-md border">
                {#each items as item (item.name)}
                    <li
                        class="flex flex-wrap items-center justify-between gap-3 p-3"
                    >
                        <div class="flex min-w-0 flex-col items-start gap-1">
                            <strong class="text-sm break-all">
                                {item.name}
                            </strong>
                            <p class="text-xs text-muted-foreground">
                                {modelLabel(item.endpoint)} · Version {item.revision}
                                {#if item.rollout}
                                    · {item.rollout.percent
                                        ? item.rollout.percent +
                                          "% to candidate"
                                        : "Shadow"}{/if}
                            </p>
                            <StatusBadge
                                status={aliasStatus(item)}
                                tone={aliasTone(item)}
                            />
                        </div>
                        <Button
                            variant="outline"
                            size="sm"
                            aria-label="Open {item.name}"
                            onclick={() =>
                                openInferenceAlias(studio, item.name)}
                        >
                            Open
                        </Button>
                    </li>
                {/each}
            </ul>
        {:else}
            <EmptyState
                title="No model names yet"
                description="Start with a registered endpoint."
            />
        {/if}
        {#if page.next_cursor}
            {@const after = String(page.next_cursor)}
            <div>
                <ActionButton variant="outline" action={() => load(after)}>
                    Load more
                </ActionButton>
            </div>
        {/if}
    {/if}
</div>
