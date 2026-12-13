<!--
    @component
    The proposed AWS access policies of a saved setup, to download and review before any
    grant. Nothing is created or changed in AWS.
-->
<script lang="ts">
    import DownloadIcon from "@lucide/svelte/icons/download";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { downloadSetupPlan, openSavedSetup, setupState } from "./setup.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const id = $derived(detail.params?.id ?? "");
    const plan = $derived(setupState(studio).accessPlan);

    function download() {
        if (studio.detail?.key === detail.key) downloadSetupPlan(studio);
    }
</script>

<div class="flex flex-col gap-3">
    {#if plan}
        <div>
            <Button onclick={download}>
                <DownloadIcon data-icon="inline-start" />
                Download access plan
            </Button>
        </div>
        <RawDetails value={plan} title="Proposed policies and review steps" />
    {:else}
        <p class="text-sm text-muted-foreground">
            Open the saved setup again to review its AWS access plan.
        </p>
    {/if}
    <div>
        <ActionButton
            variant="outline"
            action={() => openSavedSetup(studio, id)}
        >
            Back to setup
        </ActionButton>
    </div>
</div>
