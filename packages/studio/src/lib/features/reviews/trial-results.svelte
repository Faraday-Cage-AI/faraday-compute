<script lang="ts">
    import { untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { usd } from "../chat/format.ts";
    import {
        blindPairs,
        results,
        type Receipt,
        type Vote,
    } from "./reply-trials.ts";
    import type { Spec } from "./prompt-comparisons.ts";
    let { spec, receipts }: { spec: Spec; receipts: Receipt[] } = $props();
    // Order stays fixed during review. Reveal model names and timing only after the last vote.
    const pairs = untrack(() => blindPairs(receipts));
    let votes = $state<Vote[]>([]);
    const pair = $derived(pairs[votes.length]);
    const same = $derived(
        pair &&
            pair.a.toLowerCase().replace(/\s+/g, " ") ===
                pair.b.toLowerCase().replace(/\s+/g, " "),
    );
    const cost = (value: number | null) =>
        value === null ? "Unknown" : usd(value);
    const ms = (value: number | null) =>
        value === null ? "—" : Math.round(value) + " ms";
</script>

{#if pairs.length !== spec.prompts.length}
    <p role="status">
        {pairs.length} of {spec.prompts.length} pairs ready. Incomplete, filtered
        and cut-off replies are excluded from votes.
    </p>
{/if}
{#if pair}
    <h3 class="font-medium">
        Which reply would you use? · {votes.length + 1} of {pairs.length}
    </h3>
    <p class="[overflow-wrap:anywhere]">{spec.prompts[pair.index]}</p>
    <div class="grid gap-3 sm:grid-cols-2">
        {#each ["a", "b"] as side, i (side)}
            {@const letter = side.toUpperCase()}
            <div
                class="flex min-w-0 flex-col items-start gap-3 rounded-lg border p-3"
            >
                <strong>Reply {letter}</strong>
                <p class="flex-1 [overflow-wrap:anywhere] whitespace-pre-wrap">
                    {i === 0 ? pair.a : pair.b}
                </p>
                <Button
                    variant="outline"
                    disabled={same}
                    onclick={() => votes.push(i === 0 ? "a" : "b")}
                >
                    Use {letter}
                </Button>
            </div>
        {/each}
    </div>
    {#if same}<p>The replies match. Rate both together.</p>{/if}
    <div class="flex flex-wrap gap-2">
        <Button variant="outline" onclick={() => votes.push("both")}>
            Both work
        </Button>
        <Button variant="outline" onclick={() => votes.push("neither")}>
            Neither works
        </Button>
    </div>
{:else}
    <h3 class="font-medium">
        Trial results · {receipts.length} requests returned
    </h3>
    <div class="grid gap-3 sm:grid-cols-2">
        {#each results(receipts, pairs, votes) as result, i (spec.models[i])}
            <div
                class="min-w-0 space-y-1 rounded-lg border p-3 [overflow-wrap:anywhere]"
            >
                <strong>{spec.models[i]}</strong>
                <p>{result.accepted} of {pairs.length} accepted</p>
                <p>p50 {ms(result.p50)} · p95 {ms(result.p95)}</p>
                <p>
                    Estimated token cost · {cost(result.total)} for {result.count}
                    requests
                </p>
                <p>
                    Per accepted reply · {result.accepted
                        ? cost(result.perAccepted)
                        : "—"}
                </p>
            </div>
        {/each}
    </div>
    <p class="text-xs text-muted-foreground">
        Acceptance reflects your votes. Latency uses complete pairs. Token
        estimates include every returned request, even skipped replies. Check
        request history for other charges.
    </p>
{/if}
