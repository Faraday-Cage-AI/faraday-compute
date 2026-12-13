<!--
    @component
    What the tenant may still spend: compute, inference requests and active runs, and
    whether only synthetic data is allowed. Renders nothing when the catalog reports no
    allowance.
-->
<script lang="ts">
    import { managedAllowance } from "./managed.ts";
    import type { ManagedCatalog } from "./types.ts";

    interface Props {
        catalog: ManagedCatalog | null;
    }

    let { catalog }: Props = $props();

    const allowance = $derived(managedAllowance(catalog));
</script>

{#if allowance}
    <dl
        aria-label="Allowance"
        class="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground"
    >
        <div class="flex gap-1">
            <dt>Compute</dt>
            <dd class="font-medium text-foreground">{allowance.compute}</dd>
        </div>
        <div class="flex gap-1">
            <dt>Inference</dt>
            <dd class="font-medium text-foreground">{allowance.inference}</dd>
        </div>
        <div class="flex gap-1">
            <dt>Active runs</dt>
            <dd class="font-medium text-foreground">{allowance.activeRuns}</dd>
        </div>
        {#if allowance.syntheticOnly}
            <div><dt>Synthetic data only</dt></div>
        {/if}
    </dl>
{/if}
