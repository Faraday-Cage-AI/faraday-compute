<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { budgetMoney } from "#lib/format/index.ts";
    import { managedMicros } from "#lib/features/training/managed.ts";
    import Editor from "#lib/features/budgets/editor.svelte";
    import { workspaceBudget } from "#lib/features/budgets/workspace.svelte.ts";
    import { dateLabel, microDecimal } from "#lib/features/budgets/budget.ts";

    const budget = workspaceBudget({ history: false });
    const record = $derived(budget.record);
    export function refresh() {
        return budget.refresh();
    }
</script>

<section
    class="grid min-w-0 gap-3 rounded-xl border bg-card p-5 shadow-xs sm:p-6"
    aria-label="Monthly budget"
>
    <div class="flex flex-wrap items-center justify-between gap-3">
        <h2 class="font-semibold">Monthly budget</h2>
        {#if budget.admin && record}
            <Button
                disabled={budget.loading || budget.stale || budget.editing}
                variant={record.revision ? "outline" : "default"}
                onclick={budget.edit}
            >
                {record.revision ? "Edit budget" : "Set monthly budget"}
            </Button>
        {/if}
    </div>
    {#if budget.error || budget.stale}
        <div class="flex flex-wrap items-center justify-between gap-2">
            <p role="alert" class="text-sm">
                Couldn’t check the current balance.
            </p>
            <Button
                variant="outline"
                disabled={budget.loading}
                onclick={refresh}
            >
                Refresh budget
            </Button>
        </div>
    {:else if record}
        {#if record.revision}
            <p
                class="text-xl font-semibold tracking-tight [overflow-wrap:anywhere] tabular-nums"
            >
                {budgetMoney(record.available_usd)} left of {budgetMoney(
                    record.limit_usd,
                )}
            </p>
            <p class="text-sm text-muted-foreground">
                Resets {dateLabel(record.next_reset)} UTC{#if record.projects.length}{" · " +
                        record.projects.length +
                        (record.projects.length === 1
                            ? " project limit"
                            : " project limits")}{/if}
            </p>
        {:else}
            <p class="text-sm text-muted-foreground">
                No monthly limit. Set a cap for training, evaluation, storage
                and inference.
            </p>
        {/if}
        {@const storage =
            managedMicros(record.storage_reserve_usd) +
            managedMicros(record.archive_reserve_usd ?? "0")}
        {#if Number(record.recorded_usd) || Number(record.held_usd) || storage}
            <p class="text-sm [overflow-wrap:anywhere] tabular-nums">
                {budgetMoney(record.recorded_usd)} recorded · {budgetMoney(
                    record.held_usd,
                )} on hold{#if storage}
                    · {budgetMoney(microDecimal(storage))} reserved for storage{/if}
            </p>
        {/if}
        {#if budget.editing && budget.admin}
            <Editor
                initial={record}
                done={budget.saved}
                cancel={budget.cancel}
            />
        {/if}
    {:else}
        <p role="status" class="text-sm text-muted-foreground">
            Loading budget…
        </p>
    {/if}
</section>
