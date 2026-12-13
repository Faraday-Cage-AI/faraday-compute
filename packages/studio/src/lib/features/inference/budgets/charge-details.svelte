<!--
    @component
    A request's budget hold, recorded charge and reconciliation actions. `runId` is set
    when opened from a workflow comparison, and is passed on to the actions.
-->
<script lang="ts">
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import type { InferenceRequestRecord } from "../types.ts";
    import { openChargeRecovery } from "./budgets.ts";
    import { openReconcileCharge } from "./forms.ts";
    import type { ChargeRecord } from "./types.ts";

    let {
        record,
        runId = "",
    }: { record: InferenceRequestRecord; runId?: string } = $props();

    const studio = useStudio();
    const charged = $derived(record as ChargeRecord);
    const budget = $derived(charged.budget);
    const review = $derived(charged.unknown_review);
</script>

<div class="flex flex-col gap-3 text-sm">
    {#if record.status !== "pending" && review}
        <section aria-label="Outcome review" class="flex flex-col gap-2">
            <h3 class="font-medium">Outcome review</h3>
            <KeyValues
                entries={[
                    ["Marked unknown by", review.actor],
                    ["Recorded", timestamp(review.at)],
                    ["Evidence reference", review.evidence_ref],
                ]}
            />
            <p class="text-xs text-muted-foreground">
                The operator confirmed the original runner stopped. Provider
                outcome and charges remain unverified.
            </p>
        </section>
    {/if}
    {#if budget}
        <section aria-label="Charge review" class="flex flex-col gap-2">
            <h3 class="font-medium">Charge review</h3>
            <KeyValues
                entries={[
                    ["Budget", budget.name],
                    ["Held", budgetMoney(budget.held_usd)],
                    [
                        "Recorded charge",
                        budgetMoney(budget.recorded_charge_usd),
                    ],
                    ["Token estimate", budgetMoney(budget.estimated_usd)],
                ]}
            />
        </section>
    {:else}
        <p class="text-xs text-muted-foreground">
            This request predates budget accounting.
        </p>
    {/if}
    {#if record.status === "pending"}
        <p>
            Pending requests cannot be reconciled. Review whether the original
            runner has stopped first. The money hold will remain.
        </p>
        <div>
            <Button
                variant="outline"
                onclick={() => openChargeRecovery(studio, record.id, runId)}
            >
                Review unresolved request
            </Button>
        </div>
    {:else if budget}
        <div>
            <ActionButton
                variant="outline"
                action={() => openReconcileCharge(studio, record.id, runId)}
            >
                {budget.recorded_charge_usd == null
                    ? "Reconcile charge"
                    : "Correct recorded charge"}
            </ActionButton>
        </div>
        <p class="text-xs text-muted-foreground">
            Use provider billing evidence or an internal reconciliation record.
            Estimates alone do not establish a charge.
        </p>
    {/if}
</div>
