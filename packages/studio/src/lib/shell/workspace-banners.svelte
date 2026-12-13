<script lang="ts">
    import InfoIcon from "@lucide/svelte/icons/info";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    const failed = $derived(studio.workspace?.errors.length ?? 0);
</script>

{#if failed || studio.workspace?.truncated}
    <div class="mb-4 flex flex-col gap-2">
        {#if failed}
            <Alert.Root variant="destructive">
                <TriangleAlertIcon />
                <Alert.Title>
                    {failed} artifacts failed integrity checks. Inspect the local
                    store before using them.
                </Alert.Title>
            </Alert.Root>
        {/if}
        {#if studio.workspace?.truncated}
            <Alert.Root role="note">
                <InfoIcon />
                <Alert.Title>
                    Showing the first 200 artifacts. Use the CLI to inspect
                    additional versions.
                </Alert.Title>
            </Alert.Root>
        {/if}
    </div>
{/if}
