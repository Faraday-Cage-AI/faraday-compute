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
    {#each environmentCliCommands as step (step.title)}
        <section class="space-y-1">
            <h3 class="text-sm font-medium">{step.title}</h3>
            <CodeBlock code={step.code} />
        </section>
    {/each}
    <p class="text-sm text-muted-foreground">
        Use the same host as Studio. CLI benchmark --run is synchronous. Studio
        runs in the background.
    </p>
</div>
