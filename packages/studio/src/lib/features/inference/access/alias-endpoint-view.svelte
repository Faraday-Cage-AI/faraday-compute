<!--
    @component
    Shown instead of the model name form while no endpoint with a budget can be a target.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceSetup } from "../open.ts";

    const studio = useStudio();

    // Every detail view receives the open detail; this one has nothing to read from it.
    // eslint-disable-next-line no-empty-pattern
    let {}: DetailViewProps = $props();
</script>

<div class="flex flex-col gap-3 text-sm">
    <p>
        A model name points to an endpoint registered on this host with a shared
        budget.
    </p>
    <div>
        <Button onclick={() => openInferenceSetup(studio)}>Add endpoint</Button>
    </div>
</div>
