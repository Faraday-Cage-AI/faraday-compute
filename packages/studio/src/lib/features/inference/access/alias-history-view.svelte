<!--
    @component
    A model name's versions, newest page first, with a way to restore an older target.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount, untrack } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceAlias } from "../open.ts";
    import type { InferenceAlias } from "../types.ts";
    import { readAliasHistory, restoreInferenceAlias } from "./aliases.ts";
    import type { AliasVersion } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const epoch = studio.epoch;
    const name = untrack(() => detail.params?.name ?? "");

    let alias = $state<InferenceAlias | null>(null);
    let items = $state<AliasVersion[]>([]);
    let next = $state<number | string | null>(null);
    let error = $state("");

    const current = () =>
        studio.epoch === epoch && studio.detail?.key === detail.key;

    async function load(after: number | string = 0) {
        const read = await readAliasHistory(studio, name, after);
        if (!current()) return;
        studio.inference.aliasRecord = read.current;
        studio.inference.aliasHistory = read.history.items;
        alias = read.current;
        items = read.history.items;
        next = read.history.next_cursor ?? null;
    }

    onMount(() => {
        load().catch((reason: unknown) => {
            if (current())
                error =
                    reason instanceof Error ? reason.message : String(reason);
        });
    });
</script>

{#if error}
    <Alert.Root variant="destructive">
        <TriangleAlertIcon />
        <Alert.Title>The history could not be loaded.</Alert.Title>
        <Alert.Description>{error}</Alert.Description>
    </Alert.Root>
{:else if !alias}
    <div class="flex flex-col gap-2" aria-busy="true">
        <Skeleton class="h-12 w-full" />
        <Skeleton class="h-12 w-full" />
    </div>
{:else}
    {@const latest = alias}
    <div class="flex flex-col gap-4">
        <p class="text-sm">
            Restoring a target creates a new version. Its access, lease and
            budget must still be valid.
        </p>
        <ul class="flex flex-col divide-y rounded-md border">
            {#each items as item (item.revision)}
                <li
                    class="flex flex-wrap items-center justify-between gap-3 p-3"
                >
                    <div class="flex min-w-0 flex-col gap-1 text-sm">
                        <strong class="break-all">
                            Version {item.revision} · {modelLabel(
                                item.endpoint,
                            )}
                        </strong>
                        <p class="text-xs text-muted-foreground">
                            {item.action.replaceAll("_", " ")} · {timestamp(
                                item.at,
                            )}
                        </p>
                        <p>{item.reason}</p>
                    </div>
                    {#if item.revision < latest.revision && (latest.rollout || item.rollout)}
                        <span class="text-xs text-muted-foreground">
                            Staged release
                        </span>
                    {:else if item.revision < latest.revision}
                        <ActionButton
                            variant="outline"
                            size="sm"
                            aria-label="Restore target from version {item.revision}"
                            action={() =>
                                restoreInferenceAlias(studio, latest, item)}
                        >
                            Restore target
                        </ActionButton>
                    {:else}
                        <StatusBadge status="Current" />
                    {/if}
                </li>
            {/each}
        </ul>
        <div class="flex flex-wrap gap-2">
            {#if next}
                {@const after = next}
                <ActionButton variant="outline" action={() => load(after)}>
                    More history
                </ActionButton>
            {/if}
            <Button
                variant="ghost"
                onclick={() => openInferenceAlias(studio, name)}
            >
                Back to model
            </Button>
        </div>
    </div>
{/if}
