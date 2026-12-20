<script lang="ts">
    import { untrack } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { labelStatus } from "#lib/format/index.ts";
    import { cn } from "#lib/utils.js";
    import { managedComputeEstimates, managedMoney } from "./managed.ts";
    import type { ManagedRun } from "./types.ts";

    let { run, expanded = false }: { run: ManagedRun; expanded?: boolean } =
        $props();
    let open = $state(untrack(() => expanded));
    const estimates = $derived(managedComputeEstimates(run));
</script>

<Collapsible.Root bind:open>
    <Collapsible.Trigger
        class={cn(
            buttonVariants({ variant: "ghost", size: "sm" }),
            "group/compute -ml-2.5",
        )}
    >
        <ChevronRightIcon
            data-icon="inline-start"
            class="transition-transform group-data-[state=open]/compute:rotate-90"
        />
        Compute and request details
    </Collapsible.Trigger>
    <Collapsible.Content class="flex flex-col gap-2 pt-2">
        <Table.Root data-stacked aria-label="Compute charges">
            <Table.Header>
                <Table.Row>
                    <Table.Head>Compute</Table.Head>
                    <Table.Head>Allowance</Table.Head>
                    <Table.Head>Held</Table.Head>
                    <Table.Head>Recorded charge</Table.Head>
                </Table.Row>
            </Table.Header>
            <Table.Body>
                {#each run.compute ?? [] as charge, index (index)}
                    <Table.Row>
                        <Table.Cell data-wide>
                            {labelStatus(charge.stage)}
                        </Table.Cell>
                        <Table.Cell data-label="Allowance">
                            {managedMoney(charge.reserved_usd)}
                        </Table.Cell>
                        <Table.Cell data-label="Held">
                            {managedMoney(charge.held_usd)}
                        </Table.Cell>
                        <Table.Cell data-label="Recorded charge">
                            {managedMoney(charge.recorded_charge_usd)}
                        </Table.Cell>
                    </Table.Row>
                {/each}
            </Table.Body>
        </Table.Root>
        <p class="text-muted-foreground">
            Compute only. Storage and shared infrastructure are separate. Holds
            remain until charges are confirmed.
        </p>
        {#each estimates as estimate (estimate)}
            <p class="text-muted-foreground">{estimate}</p>
        {/each}
        {#if estimates.length}
            <small class="text-xs text-muted-foreground">
                Training uses billable seconds. Serving includes startup through
                cleanup.
            </small>
        {/if}
        <RawDetails value={run.request} title="Run configuration" />
        <details class="text-xs">
            <summary class="cursor-pointer py-1.5">Run reference</summary>
            <code class="break-all select-all">{run.id}</code>
        </details>
    </Collapsible.Content>
</Collapsible.Root>
