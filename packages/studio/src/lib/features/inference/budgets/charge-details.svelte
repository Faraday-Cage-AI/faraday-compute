<!--
    @component
    A request's budget hold, recorded charge and reconciliation actions. `runId` is set
    when opened from a workflow comparison. Owned by the budgets track.
-->
<script lang="ts">
    import type { InferenceRequestRecord } from "../types.ts";

    let {
        record,
        runId = "",
    }: { record: InferenceRequestRecord; runId?: string } = $props();
</script>

{#if runId}
    <span class="sr-only">{record.id}</span>
{/if}
