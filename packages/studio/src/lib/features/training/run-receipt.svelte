<script lang="ts">
    import AwsBilling from "./aws-billing.svelte";
    import { untrack } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import { Button, buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import * as Table from "#lib/components/ui/table/index.js";
    import { labelStatus } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { cn } from "#lib/utils.js";
    import {
        managedActive,
        managedComputeEstimates,
        managedMoney,
    } from "./managed.ts";
    import type { ManagedRun } from "./types.ts";

    let { run, expanded = false }: { run: ManagedRun; expanded?: boolean } =
        $props();
    let open = $state(untrack(() => expanded));
    const estimates = $derived(managedComputeEstimates(run));
    const studio = useStudio();
    const usage = $derived(run.compute_estimates?.training);
    const interrupted = $derived(
        run.phase === "stopped" &&
            run.stop_requested === true &&
            run.progress?.check_interrupted_training === true &&
            !usage,
    );
    const canCheck = $derived(
        studio.workspace?.workspace_role === "admin" &&
            !managedActive(run) &&
            !!run.revision &&
            (interrupted ||
                (!!usage?.instance &&
                    Number.isSafeInteger(usage.seconds) &&
                    Number(usage.seconds) > 0)) &&
            run.compute?.some(
                (charge) =>
                    charge.stage === "training" &&
                    Number(charge.held_usd) > 0 &&
                    charge.recorded_charge_usd == null,
            ),
    );
    const receipt = $derived(
        [
            studio.epoch,
            studio.workspaceId,
            run.id,
            run.revision,
            canCheck,
            interrupted,
            usage?.instance,
            usage?.seconds,
        ].join("/"),
    );
    let checking = $state(false);
    let checked = $state<{ key: string; message: string }>();

    async function verifyTraining() {
        if (!canCheck || checking) return;
        const key = receipt;
        checking = true;
        checked = undefined;
        try {
            const meter = await studio.post<{
                run_id: string;
                revision: number;
                status: string;
                instance?: string;
                billable_seconds?: number;
                pending_ms?: number;
                checked_at: string;
            }>(`/v1/managed-runs/${run.id}/training-meter/verify`, {
                revision: run.revision,
            });
            if (key !== receipt) return;
            if (
                meter.run_id !== run.id ||
                meter.revision !== run.revision ||
                !Number.isFinite(Date.parse(meter.checked_at))
            )
                throw new Error("Receipt changed");
            if (interrupted && meter.status === "stopped_pending") {
                if (
                    !Number.isSafeInteger(meter.pending_ms) ||
                    Number(meter.pending_ms) < 0 ||
                    meter.instance !== undefined ||
                    meter.billable_seconds !== undefined
                )
                    throw new Error("Ambiguous wait time");
                const seconds = (
                    Number(meter.pending_ms) / 1000
                ).toLocaleString("en-US", { maximumFractionDigits: 3 });
                checked = {
                    key,
                    message: `Stopped after ${seconds}s pending. AWS reported no GPU or billable time. The charge is unknown and the hold stays in place.`,
                };
                return;
            }
            if (
                meter.status !== "usage_verified" ||
                meter.pending_ms !== undefined ||
                typeof meter.instance !== "string" ||
                !/^ml\.[a-z0-9]+\.\d*xlarge$/.test(meter.instance) ||
                !Number.isSafeInteger(meter.billable_seconds) ||
                Number(meter.billable_seconds) < 1 ||
                (!interrupted &&
                    (meter.instance !== usage?.instance ||
                        meter.billable_seconds !== usage?.seconds))
            )
                throw new Error("Receipt changed");
            const time = new Date(meter.checked_at).toLocaleString();
            checked = {
                key,
                message: `AWS confirmed ${meter.billable_seconds} billable seconds on ${meter.instance} and cleanup as of ${time}. The hold stays until billing review.`,
            };
        } catch {
            checked = {
                key,
                message:
                    "Couldn’t verify AWS usage. Refresh this receipt and try again. No charges changed.",
            };
        } finally {
            checking = false;
        }
    }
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
            {#if run.customer_compute}Estimates exclude provider credits.{/if}
        </p>
        {#each estimates as estimate (estimate)}
            <p class="text-muted-foreground">{estimate}</p>
        {/each}
        {#if estimates.length}
            <small class="text-xs text-muted-foreground">
                {#if Object.values(run.compute_estimates ?? {}).some((row) => row.basis === "kubernetes_job")}
                    Job estimates include scheduling time at the approved
                    cluster rate.
                {:else}
                    Training uses billable seconds.
                {/if}
                Serving includes startup through cleanup.
            </small>
        {/if}
        {#if canCheck}
            <Button
                type="button"
                class="self-start"
                size="sm"
                variant="outline"
                disabled={checking}
                onclick={verifyTraining}
            >
                {checking ? "Checking AWS…" : "Verify AWS training usage"}
            </Button>
            <p role="status" class="text-xs text-muted-foreground">
                {checked?.key === receipt
                    ? checked.message
                    : "Checks runtime and cleanup. No GPU starts or billing changes."}
            </p>
        {/if}
        <AwsBilling {run} />
        <RawDetails value={run.request} title="Run configuration" />
        <details class="text-xs">
            <summary class="cursor-pointer py-1.5">Run reference</summary>
            <code class="break-all select-all">{run.id}</code>
        </details>
    </Collapsible.Content>
</Collapsible.Root>
