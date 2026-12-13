<!--
    @component
    How to run an endpoint load test with the CLI. The preview sends no provider
    requests; execution stays on the operator host.
-->
<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import CodeBlock from "#lib/components/studio/code-block.svelte";
    import { openProviderSetup } from "#lib/features/developer/provider-setup.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { benchmarkCommand } from "./logic.ts";

    // Every detail view receives the open detail; this one has nothing to read from it.
    // eslint-disable-next-line no-empty-pattern
    let {}: DetailViewProps = $props();

    const studio = useStudio();
</script>

<div class="flex flex-col gap-4">
    <p class="text-sm text-muted-foreground">
        Choose your model providers and use the same independent suite and
        lesson set as your quality comparison.
    </p>
    <div>
        <ActionButton
            variant="outline"
            requiresConnection={false}
            action={() => openProviderSetup(studio)}
        >
            Set up model providers
        </ActionButton>
    </div>
    <CodeBlock code={benchmarkCommand} />
    <p class="text-sm text-muted-foreground">
        The preview sends no provider requests. Defaults include one warmup
        request per model/arm, an error limit of five, and a five-minute
        deadline for starting new requests. Every setting is included in the
        approved preview.
    </p>
    <p class="text-xs text-muted-foreground">
        Running calls may finish after cancellation. These limits are not a
        dollar spending cap. Results measure endpoint requests, not the full ERP
        or code workflow, and cannot approve a model release.
    </p>
</div>
