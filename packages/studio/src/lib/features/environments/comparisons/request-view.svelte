<!--
    @component
    "Request evidence": one recorded attempt of a comparison run, read from the saved
    report. Shows its outcome, what the ledger recorded, the captured trace when one
    reached the inbox and its metadata. Reading it never retries or charges anything.
-->
<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { onMount, untrack } from "svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import RawDetails from "#lib/components/studio/raw-details.svelte";
    import * as Alert from "#lib/components/ui/alert/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Skeleton } from "#lib/components/ui/skeleton/index.js";
    import { openInferenceBudget } from "#lib/features/inference/open.ts";
    import { openTrace } from "#lib/features/traces/open.ts";
    import { budgetMoney, labelStatus, timestamp } from "#lib/format/index.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openEnvironmentReport } from "../open.ts";
    import Issues from "./issues.svelte";
    import {
        comparisonRequestExplanation,
        comparisonRequestStatus,
    } from "./messages.ts";
    import { reportPath } from "./report-poll.svelte.ts";
    import type { ComparisonReport, RequestEvidence } from "./types.ts";

    let { detail }: DetailViewProps = $props();

    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const runId = untrack(() => detail.params?.id ?? "");
    const requestId = untrack(() => detail.params?.request ?? "");
    const key = untrack(() => detail.key);
    const epoch = untrack(() => studio.epoch);

    let report = $state.raw<ComparisonReport | null>(null);
    let entry = $state.raw<RequestEvidence | null>(null);
    let failure = $state("");

    const current = () =>
        epoch === studio.epoch &&
        studio.connected &&
        studio.detail?.key === key;

    onMount(async () => {
        try {
            const saved = await studio.api<ComparisonReport>(reportPath(runId));
            if (!current()) return;
            const found = (saved.request_evidence ?? []).find(
                (e) => e.id === requestId,
            );
            if (!found)
                throw new Error(
                    "This attempt is not in the saved comparison report.",
                );
            report = saved;
            entry = found;
        } catch (error) {
            if (current())
                failure =
                    error instanceof Error ? error.message : String(error);
        }
    });
</script>

<div class="flex flex-col gap-4 text-sm">
    <div class="flex flex-wrap gap-2">
        <Button
            variant="outline"
            onclick={() => openEnvironmentReport(studio, runId)}
        >
            Back to comparison
        </Button>
        {#if entry?.review_budget}
            {@const budget = entry.review_budget}
            <Button
                variant="outline"
                onclick={() => openInferenceBudget(studio, budget, runId)}
            >
                Review budget
            </Button>
        {/if}
    </div>
    {#if failure}
        <Alert.Root variant="destructive">
            <Alert.Title>{failure}</Alert.Title>
        </Alert.Root>
    {:else if !entry || !report}
        <div class="flex flex-col gap-2" aria-busy="true">
            <span class="sr-only">Loading request…</span>
            <Skeleton class="h-5 w-48" />
            <Skeleton class="h-16 w-full" />
        </div>
    {:else}
        {@const e = entry}
        <h3 class="font-medium">{comparisonRequestStatus(e)}</h3>
        <p class="text-muted-foreground">{comparisonRequestExplanation(e)}</p>
        {#if e.failure}
            <Issues issues={[e.failure]} title="Recorded stop reason" />
        {/if}
        <KeyValues
            entries={[
                [
                    "Endpoint",
                    e.endpoint ? modelLabel(e.endpoint) : "Not recorded",
                ],
                ["Task", e.task_id || "Not recorded"],
                ["Step", e.step ? String(e.step) : "Not recorded"],
                [
                    "Attempted",
                    e.attempted_at ? timestamp(e.attempted_at) : "Not recorded",
                ],
                ["Attempt ID", e.id],
                ["Ledger checked", timestamp(report.evidence_checked_at)],
            ]}
        />
        <section
            aria-label="Captured trace"
            class="flex flex-col gap-2 rounded-lg border p-3"
        >
            <h3 class="font-medium">Captured trace</h3>
            {#if e.captured_trace}
                {@const trace = e.captured_trace}
                <p>
                    {labelStatus(trace.status)} · Evaluation evidence. Kept out of
                    training.
                </p>
                <div>
                    <Button
                        variant="link"
                        size="sm"
                        class="h-auto px-0"
                        onclick={() => openTrace(studio, { id: trace.id })}
                    >
                        Open captured trace
                    </Button>
                </div>
            {:else}
                <p class="text-muted-foreground">
                    No capture is linked to this request. Capture may be off,
                    pending or omitted. Refresh the report after checking
                    delivery.
                </p>
            {/if}
        </section>
        {#if e.ledger_recorded}
            <section aria-label="Request charge" class="flex flex-col gap-2">
                <KeyValues
                    entries={[
                        ["Held", budgetMoney(e.budget?.held_usd)],
                        [
                            "Recorded charge",
                            budgetMoney(e.budget?.recorded_charge_usd),
                        ],
                    ]}
                />
                <p class="text-xs text-muted-foreground">
                    The hold remains until an operator records a charge. Review
                    this request's charge in Inference.
                </p>
            </section>
        {:else}
            <p class="text-xs text-muted-foreground">
                There is no recorded reservation to reconcile for this attempt.
            </p>
        {/if}
        <RawDetails value={e} title="Request metadata" />
    {/if}
</div>
