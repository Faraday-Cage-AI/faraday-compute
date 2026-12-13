<!--
    @component
    Why a trace captured from a workflow comparison stays out of training, with a link to
    the comparison report when its provenance is verified.
-->
<script lang="ts">
    import InfoIcon from "@lucide/svelte/icons/info";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { openEnvironmentReport } from "#lib/features/environments/open.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { TraceComparison } from "./types.ts";

    let { source }: { source: TraceComparison } = $props();

    const studio = useStudio();
    const verified = $derived(source.state === "evaluation");
    const title = $derived(
        !verified
            ? "Comparison provenance needs attention"
            : source.split === "test"
              ? "Kept out of training: test comparison"
              : "Kept out of training: development comparison",
    );
</script>

<Alert.Root role="note">
    <InfoIcon />
    <Alert.Title>{title}</Alert.Title>
    <Alert.Description class="flex flex-col items-start gap-1">
        <p>{source.reason ?? ""}</p>
        {#if verified && source.run_id}
            {@const runId = source.run_id}
            <Button
                variant="link"
                size="sm"
                class="h-auto px-0"
                onclick={() => openEnvironmentReport(studio, runId)}
            >
                Open comparison report
            </Button>
        {/if}
        <p class="text-xs text-muted-foreground">
            You can inspect or withdraw this capture. Training approval and
            managed exports are blocked. Existing downloaded copies need
            separate review.
        </p>
    </Alert.Description>
</Alert.Root>
