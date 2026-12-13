<script lang="ts">
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import type { Detail } from "#lib/state/types.ts";
    import type { DetailViewLoader } from "./detail-views.ts";

    let { detail, loader }: { detail: Detail; loader?: DetailViewLoader } =
        $props();

    const loading = $derived(loader?.());
</script>

{#if !loading}
    <p class="text-sm text-muted-foreground">
        This record cannot be shown here yet.
    </p>
{:else}
    {#await loading}
        <div class="flex flex-col gap-2" aria-busy="true">
            <Skeleton class="h-4 w-2/3" />
            <Skeleton class="h-4 w-1/2" />
            <Skeleton class="h-24 w-full" />
        </div>
    {:then view}
        <view.default {detail} />
    {:catch}
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>This view could not be loaded.</Alert.Title>
            <Alert.Description>Reload the page to try again.</Alert.Description>
        </Alert.Root>
    {/await}
{/if}
