<script lang="ts">
    import InfoIcon from "@lucide/svelte/icons/info";
    import TriangleAlertIcon from "@lucide/svelte/icons/triangle-exclamation-point";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { useStudio } from "#lib/state/context.ts";

    const studio = useStudio();
    const notice = $derived(studio.notice);
</script>

<!-- Always in the page, so screen readers announce each new message. -->
<div
    role="status"
    aria-live="polite"
    aria-atomic="true"
    class="pointer-events-none fixed inset-x-4 bottom-4 flex justify-center sm:inset-x-auto sm:right-6 sm:bottom-6"
>
    {#if notice.visible && notice.message}
        <!-- The status region announces the message, so the Alert's own role is removed. -->
        <Alert.Root
            role={undefined}
            variant={notice.error ? "destructive" : "default"}
            data-error={notice.error}
            class="pointer-events-auto w-auto max-w-sm shadow-lg"
        >
            {#if notice.error}
                <TriangleAlertIcon />
            {:else}
                <InfoIcon />
            {/if}
            <Alert.Title>{notice.message}</Alert.Title>
        </Alert.Root>
    {/if}
</div>
