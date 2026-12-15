<script lang="ts">
    import { useStudio } from "#lib/state/context.ts";
    import { copyText } from "#lib/features/developer/clipboard.ts";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import type { ComparisonPlan, ComparisonReport } from "./types.ts";
    let { plan, report }: { plan: ComparisonPlan; report?: ComparisonReport } =
        $props();
    const studio = useStudio();
    const result = $derived(report?.prompt_search);
    const names: Record<string, string> = {
        original: "Original",
        concise: "Answer only",
        format: "Strict format",
    };
</script>

<section
    class="space-y-3 rounded-lg border p-3 text-sm"
    aria-label="Prompt search"
>
    <div>
        <h3 class="font-medium">
            {result?.complete
                ? !result.selected
                    ? "No prompt recommended"
                    : result.selected === "original"
                      ? "Keep the original prompt"
                      : "Suggested prompt"
                : "Try to improve the prompt"}
        </h3>
        <p class="text-xs text-muted-foreground">
            {#if result?.complete && !result.selected}
                No prompt beat a constant answer while keeping every prior pass.
                Review the misses or add more varied tasks.
            {:else if result?.complete}
                {result.reason === "perfect"
                    ? "All selected development tasks passed. Search stopped."
                    : "All three prompts checked."} Your model is unchanged.
            {:else if report && !["queued", "running", "incomplete"].includes(report.status ?? "")}
                Search ended before verification. No prompt was selected.
            {:else}
                Stop when every development task passes. Keep a change only if
                it fixes a miss and keeps every prior pass.
            {/if}
        </p>
        {#if plan.batches?.[0]?.constant_ceiling !== undefined}
            <p class="mt-1 text-xs text-muted-foreground">
                Best possible score for one repeated answer · {plan.batches[0]
                    .constant_ceiling} / {plan.unique_tasks_per_model}
            </p>
        {/if}
    </div>
    <ol class="space-y-2">
        {#each plan.batches ?? [] as b (b.id)}
            {@const round = result?.rounds.find((r) => r.variant === b.variant)}
            {@const selected = result?.selected === b.variant}
            <li class="rounded-md bg-muted/50 p-2">
                <div
                    class="flex flex-wrap items-baseline justify-between gap-1.5"
                >
                    <span class="font-medium">{names[b.variant ?? ""]}</span>
                    {#if round}
                        <span class="text-xs tabular-nums">
                            {round.passed} / {plan.unique_tasks_per_model} passed
                            · {(round.elapsed_ms / 1000).toFixed(1)} s
                            {#if selected}
                                · Selected{:else if round.lost}
                                · Lost {round.lost} prior {round.lost === 1
                                    ? "pass"
                                    : "passes"}{:else if !round.accepted}
                                · No gain{/if}
                        </span>
                    {:else if result?.complete}<span class="text-xs">
                            Skipped
                        </span>{/if}
                </div>
                {#if !report || selected}
                    <p class="mt-1 text-xs text-muted-foreground">
                        {b.prompt_prefix?.trim() || "Send the input unchanged."}
                    </p>
                {/if}
            </li>
        {/each}
    </ol>
    {#if result?.complete && result.prefix}
        {@const prefix = result.prefix}
        <ActionButton
            variant="outline"
            action={() =>
                copyText(
                    studio,
                    prefix,
                    "Copied. Paste before the user input.",
                )}
        >
            Copy prompt prefix
        </ActionButton>
    {/if}
    <p class="text-xs text-muted-foreground">
        {#if report}
            The comparison table covers the original prompt. The request log
            includes every attempt.
        {:else}
            Prefixes go before the input. No training or deployment. The final
            test stays separate.
        {/if}
    </p>
</section>
