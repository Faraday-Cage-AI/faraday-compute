<!--
    @component
    "Back to comparison" when the view was opened from workflow comparison `runId`.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { openEnvironmentReport } from "#lib/features/environments/open.ts";
    import { useStudio } from "#lib/state/context.ts";

    let { runId = "" }: { runId?: string } = $props();

    const studio = useStudio();
</script>

{#if runId}
    <div>
        <Button
            variant="outline"
            onclick={() => openEnvironmentReport(studio, runId)}
        >
            Back to comparison
        </Button>
    </div>
{/if}
