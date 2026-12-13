<!--
    @component
    A model name change whose outcome is unknown. The person reads the current version
    before trying another change.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceAlias, openInferenceAliases } from "../open.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
</script>

<div class="flex flex-col gap-3 text-sm">
    <p>{detail.params?.message}</p>
    <p>Open the current version before trying another change.</p>
    <div class="flex flex-wrap gap-2">
        <Button
            onclick={() =>
                openInferenceAlias(studio, detail.params?.name ?? "")}
        >
            Check current version
        </Button>
        <Button variant="ghost" onclick={() => openInferenceAliases(studio)}>
            All model names
        </Button>
    </div>
</div>
