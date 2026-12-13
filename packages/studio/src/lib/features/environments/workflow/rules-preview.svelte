<!--
    @component
    The evaluation rules a comparison preview will apply. Rendered inside the preview.
-->
<script lang="ts">
    import type { BenchmarkPlan } from "../types.ts";

    let { plan }: { plan: BenchmarkPlan } = $props();
</script>

<div data-plan={plan.approval_digest ? "" : undefined}></div>
