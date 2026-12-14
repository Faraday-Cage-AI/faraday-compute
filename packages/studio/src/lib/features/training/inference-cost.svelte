<script lang="ts">
    import * as Table from "#lib/components/ui/table/index.js";
    import { managedMoney } from "./managed.ts";
    import type { ManagedRun } from "./types.ts";

    let { cost }: { cost: NonNullable<ManagedRun["inference_cost"]> } =
        $props();
    const windows = $derived([
        { label: "Evaluation", usage: cost.evaluation },
        { label: "Full session", usage: cost.session },
    ]);
</script>

<section aria-label="Inference cost" class="flex flex-col gap-2">
    <h3 class="text-sm font-medium">Inference cost</h3>
    {#if cost.delivery}
        {@const delivery = cost.delivery}
        <div class="text-sm tabular-nums">
            {#if delivery.estimated_usd_per_1000_completed != null}
                <strong class="font-medium">
                    {managedMoney(delivery.estimated_usd_per_1000_completed)}
                    per 1,000 completed requests
                </strong>
            {/if}
            <p class="text-xs text-muted-foreground">
                {delivery.completed.toLocaleString()} of {delivery.requests.toLocaleString()}
                requests completed. Completion measures delivery only.
            </p>
        </div>
    {/if}
    {#if cost.evaluation || cost.session}
        <Table.Root aria-label="Estimated inference cost">
            <Table.Header>
                <Table.Row>
                    <Table.Head>Window</Table.Head>
                    <Table.Head class="text-right">Tokens in / out</Table.Head>
                    <Table.Head class="text-right">Estimate</Table.Head>
                    <Table.Head class="text-right">Per 1M tokens</Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each windows as { label, usage } (label)}
                    {#if usage}
                        <Table.Row class="tabular-nums">
                            <Table.Cell>{label}</Table.Cell>
                            <Table.Cell class="text-right">
                                {usage.prompt_tokens.toLocaleString()} / {usage.completion_tokens.toLocaleString()}
                            </Table.Cell>
                            <Table.Cell class="text-right">
                                {managedMoney(usage.estimated_usd)}
                            </Table.Cell>
                            <Table.Cell class="text-right">
                                {managedMoney(usage.effective_usd_per_million)}
                            </Table.Cell>
                        </Table.Row>
                    {/if}
                {/each}
            </Table.Body>
        </Table.Root>
    {/if}
    <p class="text-xs text-muted-foreground">
        {#if cost.startup_estimated_usd}
            Startup cost about {managedMoney(cost.startup_estimated_usd)}.
        {/if}
        {#if cost.delivery || cost.session}
            Full session estimates include startup, evaluation, failed calls and
            idle time. Training is separate.
        {/if}
        {#if cost.session || cost.evaluation}
            Token rates combine input and output.
        {/if}
    </p>
</section>
