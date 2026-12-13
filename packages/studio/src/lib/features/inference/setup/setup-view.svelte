<!--
    @component
    Starts a new endpoint setup: reads the provider catalog and budgets, then replaces
    itself with the setup form. Shows the failure, with a retry, when the reads fail.
-->
<script lang="ts">
    import { onMount } from "svelte";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { startInferenceSetup } from "./setup.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    let failure = $state("");

    async function start() {
        failure = "";
        const epoch = studio.epoch;
        const own = () =>
            studio.epoch === epoch && studio.detail?.key === detail.key;
        try {
            const opened = await startInferenceSetup(studio);
            if (!opened && !studio.connected && own()) studio.closeDetail();
        } catch (error) {
            if (own())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    }

    onMount(() => void start());
</script>

{#if failure}
    <div class="flex flex-col gap-3">
        <Alert.Root variant="destructive">
            <TriangleAlertIcon />
            <Alert.Title>Endpoint setup could not be opened.</Alert.Title>
            <Alert.Description>{failure}</Alert.Description>
        </Alert.Root>
        <div>
            <ActionButton variant="outline" action={start}>
                Try again
            </ActionButton>
        </div>
    </div>
{:else}
    <div class="flex flex-col gap-2" aria-busy="true">
        <p class="text-sm text-muted-foreground">
            Loading providers and budgets…
        </p>
        <Skeleton class="h-24 w-full" />
    </div>
{/if}
