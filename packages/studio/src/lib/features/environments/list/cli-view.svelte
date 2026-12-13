<!--
    @component
    The workflow environment CLI commands. Runs started from the CLI use the operator
    host's saved endpoint and budget configuration.
-->
<script lang="ts">
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { environmentCliCommands } from "./actions.ts";

    // Every detail view receives the open detail; this one has nothing to read from it.
    // eslint-disable-next-line no-empty-pattern
    let {}: DetailViewProps = $props();
</script>

<div class="flex flex-col gap-3">
    <CodeBlock code={environmentCliCommands} />
    <p class="text-sm text-muted-foreground">
        CLI previews use saved endpoint and budget configuration on the same
        operator host. CLI benchmark --run is synchronous. Studio runs in the
        background; use its report or env stop to request a stop.
    </p>
</div>
