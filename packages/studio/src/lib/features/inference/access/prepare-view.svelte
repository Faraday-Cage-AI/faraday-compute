<!--
    @component
    Shown instead of the access form while no endpoint has an available shared budget.
-->
<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openInferenceBudgets, openInferenceSetup } from "../open.ts";

    const studio = useStudio();

    // Every detail view receives the open detail; this one has nothing to read from it.
    // eslint-disable-next-line no-empty-pattern
    let {}: DetailViewProps = $props();
</script>

<div class="flex flex-col gap-3 text-sm">
    <p>
        Register an endpoint and attach an available shared budget before
        connecting an application.
    </p>
    <div class="flex flex-wrap gap-2">
        <Button onclick={() => openInferenceSetup(studio)}>Add endpoint</Button>
        <Button variant="outline" onclick={() => openInferenceBudgets(studio)}>
            Manage budgets
        </Button>
    </div>
</div>
