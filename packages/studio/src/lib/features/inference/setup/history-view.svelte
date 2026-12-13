<!--
    @component
    A saved setup's history: each saved, revised, approved or withdrawn version with its
    time, actor and digest, newest first.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { labelStatus, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openSavedSetup } from "./setup.ts";
    import type { SetupEvent } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $derived(detail.params?.id ?? "");

    let events = $state<SetupEvent[] | null>(null);
    let failure = $state("");

    onMount(() => void load());

    async function load() {
        failure = "";
        try {
            const loaded = await studio.api<SetupEvent[]>(
                `/v1/inference/setups/${encodeURIComponent(id)}/events`,
            );
            if (studio.epoch !== epoch || studio.detail?.key !== detail.key)
                return;
            events = loaded;
        } catch (error) {
            if (studio.epoch === epoch && studio.detail?.key === detail.key)
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }
</script>

<div class="flex flex-col gap-3">
    {#if failure}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>This history could not be loaded.</Alert.Title>
            <Alert.Description>{failure}</Alert.Description>
        </Alert.Root>
    {:else if !events}
        <div class="flex flex-col gap-2" aria-busy="true">
            <Skeleton class="h-16 w-full" />
        </div>
    {:else}
        <ol class="flex flex-col gap-2">
            {#each events as event, index (index)}
                <li class="flex flex-col gap-1 rounded-md border p-3 text-sm">
                    <strong class="font-medium">
                        {labelStatus(event.action)}
                    </strong>
                    <p class="text-xs text-muted-foreground">
                        {timestamp(event.at)} · {event.actor ?? ""}
                    </p>
                    <p class="font-mono text-xs break-all">
                        {event.detail?.digest ?? ""}
                    </p>
                </li>
            {/each}
        </ol>
    {/if}
    <div>
        <ActionButton
            variant="outline"
            action={() => openSavedSetup(studio, id)}
        >
            Back to setup
        </ActionButton>
    </div>
    <p class="text-xs text-muted-foreground">
        Latest 200 events. The CLI also exposes each saved configuration.
    </p>
</div>
