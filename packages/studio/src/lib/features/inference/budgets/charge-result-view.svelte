<!--
    @component
    What a recovery or charge write returned: the outcome marked unknown, the charge
    recorded, or that the update was not confirmed and the saved request must be checked.
    Nothing here sends another write.
-->
<script lang="ts">
    import { untrack } from "svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { chargeResults, openChargeRecovery } from "./budgets.ts";
    import ChargeDetails from "./charge-details.svelte";
    import ComparisonReturn from "./comparison-return.svelte";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const id = untrack(() => detail.params?.id ?? "");
    const runId = untrack(() => detail.params?.runId ?? "");
    const result = untrack(() => chargeResults(studio).items[id]);
</script>

<div class="flex flex-col gap-4 text-sm">
    {#if !result || result.outcome === "unconfirmed"}
        <p class="rounded-lg border bg-muted/40 p-3">
            The update was not confirmed. It may already be saved. Check the
            current request before taking another action. No model call was
            retried.
        </p>
        {#if result}
            <Alert.Root variant="destructive">
                <Alert.Title>{result.error}</Alert.Title>
            </Alert.Root>
        {/if}
        <ComparisonReturn {runId} />
        <div>
            <Button onclick={() => openChargeRecovery(studio, id, runId)}>
                Check saved request
            </Button>
        </div>
    {:else}
        <ComparisonReturn {runId} />
        {#if result.outcome === "unknown"}
            <p class="rounded-lg border bg-muted/40 p-3">
                The local concurrency slot is available again. The request
                allowance stays used and funds remain held. Review provider
                billing evidence before recording a charge.
            </p>
        {/if}
        <ChargeDetails record={result.record} {runId} />
        <RawDetails value={result.record} title="Request metadata" />
    {/if}
</div>
