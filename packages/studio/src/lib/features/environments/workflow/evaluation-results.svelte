<!--
    @component
    A comparison report's results against its frozen evaluation rules. Rendered inside the
    report.
-->
<script lang="ts">
    import type { EnvironmentReport } from "../types.ts";

    let { report }: { report: EnvironmentReport } = $props();
</script>

<div data-report={report.id ? "" : undefined}></div>
