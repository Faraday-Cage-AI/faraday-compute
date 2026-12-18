<!--
    @component
    "Review unresolved request": a read-only check of whether the local runner still
    holds a pending request. Only a check that allows it offers "Mark outcome unknown";
    reading never changes the outcome or funds. A check that settles after the view
    closed or the connection changed is dropped.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount, untrack } from "svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import StatusBadge from "#lib/components/studio/status-badge.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { budgetMoney, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { recoveryPath, runnerExplanation } from "./budgets.ts";
    import ChargeDetails from "./charge-details.svelte";
    import ComparisonReturn from "./comparison-return.svelte";
    import { openMarkUnknown } from "./forms.ts";
    import type { RecoveryPreview } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const id = untrack(() => detail.params?.id ?? "");
    const runId = untrack(() => detail.params?.runId ?? "");
    const key = untrack(() => detail.key);
    const epoch = untrack(() => studio.epoch);

    let preview = $state.raw<RecoveryPreview | null>(null);
    let checking = $state(false);
    let failure = $state("");
    let ticket = 0;

    const current = () =>
        epoch === studio.epoch &&
        studio.connected &&
        studio.detail?.key === key;

    async function check() {
        const mine = ++ticket;
        checking = true;
        try {
            const read = await studio.api<RecoveryPreview>(recoveryPath(id));
            if (!current() || mine !== ticket) return;
            preview = read;
            failure = "";
        } catch (error) {
            if (current() && mine === ticket)
                failure =
                    error instanceof Error ? error.message : String(error);
        } finally {
            if (mine === ticket) checking = false;
        }
    }

    onMount(() => {
        void check();
    });
</script>

<div class="flex flex-col gap-4 text-sm">
    <ComparisonReturn {runId} />
    {#if failure}
        <Alert.Root variant="destructive">
            <Alert.Title>The runner check could not be read.</Alert.Title>
            <Alert.Description>{failure}</Alert.Description>
        </Alert.Root>
    {/if}
    {#if preview}
        {@const p = preview}
        {@const record = p.request}
        <div class="flex flex-wrap items-center gap-2">
            <StatusBadge status={record.status} />
            <Button
                variant="link"
                size="sm"
                class="h-auto px-0"
                disabled={checking}
                onclick={check}
            >
                Refresh check
            </Button>
        </div>
        <p class="rounded-lg border bg-muted/40 p-3">
            {runnerExplanation(p.runner_state)}
        </p>
        <KeyValues
            entries={[
                ["Endpoint", modelLabel(record.endpoint)],
                ["Request", record.id],
                ["Started", timestamp(record.started_at)],
                [
                    "Held",
                    record.budget
                        ? budgetMoney(record.budget.held_usd)
                        : "No accounting record",
                ],
                ["Checked", timestamp(p.checked_at)],
            ]}
        />
        {#if p.can_acknowledge}
            <section
                aria-label="Keep the outcome honest"
                class="flex flex-col gap-2"
            >
                <h3 class="font-medium">Keep the outcome honest</h3>
                <p>
                    Marking this request unknown releases its local concurrency
                    slot. Its request allowance stays used and its money stays
                    held. This does not cancel provider work, recover an answer
                    or send another request.
                </p>
                <div>
                    <Button
                        onclick={() =>
                            openMarkUnknown(studio, {
                                id,
                                runId,
                                epoch,
                                preview: p,
                            })}
                    >
                        Mark outcome unknown
                    </Button>
                </div>
            </section>
        {/if}
        {#if record.status !== "pending"}
            <ChargeDetails {record} {runId} />
        {/if}
    {:else if !failure}
        <div class="flex flex-col gap-2" aria-busy="true">
            <span class="sr-only">Checking the runner…</span>
            <Skeleton class="h-5 w-48" />
            <Skeleton class="h-16 w-full" />
        </div>
    {/if}
</div>
