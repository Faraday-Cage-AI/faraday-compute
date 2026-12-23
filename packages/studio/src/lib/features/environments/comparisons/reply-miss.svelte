<script lang="ts">
    import type { Snippet } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import {
        criteria,
        type MissFilter,
        type MissDetail,
    } from "./reply-review.ts";
    let {
        item,
        prompts,
        inspect,
        busy,
        back,
        children,
    }: {
        item: MissDetail;
        prompts: boolean;
        inspect: (filter: MissFilter) => void;
        busy: boolean;
        back: () => void;
        children: Snippet;
    } = $props();
    const reason = $derived(
        criteria.find((check) => check.id === item.criterion),
    );
</script>

<div class="flex flex-wrap items-center justify-between gap-2">
    <div>
        <h4 class="font-semibold">
            {reason ? "Missed · " + reason.label : "Declined replies"}
        </h4>
        <p class="text-xs [overflow-wrap:anywhere] text-muted-foreground">
            {prompts
                ? "Request " + item.task_id
                : "Task " + item.task_id + " · Trial " + item.repetition}
        </p>
    </div>
    <Button variant="outline" disabled={busy} onclick={back}>
        Back to results
    </Button>
</div>
{@render children()}
<article class="min-w-0 space-y-2 rounded-lg border p-3">
    <h4 class="text-xs font-medium text-muted-foreground">
        Reply · {item.accepted ? "Accepted overall" : "Declined overall"}
    </h4>
    <p dir="auto" class="[overflow-wrap:anywhere] whitespace-pre-wrap">
        {item.reply}
    </p>
</article>
{#if Object.keys(item.criteria).length}
    <dl class="divide-y text-sm">
        {#each criteria as check (check.id)}
            {@const met = item.criteria[check.id]}
            {#if met !== undefined}
                <div class="flex items-baseline justify-between gap-3 py-2">
                    <dt>{check.label}</dt>
                    <dd
                        class={met
                            ? "text-muted-foreground"
                            : "font-medium text-destructive"}
                    >
                        {met ? "Met" : "Missed"}
                    </dd>
                </div>
            {/if}
        {/each}
    </dl>
{/if}
{#if item.revision}
    <div class="space-y-1">
        <h4 class="text-xs font-medium text-muted-foreground">
            Your suggested reply
        </h4>
        <p dir="auto" class="[overflow-wrap:anywhere] whitespace-pre-wrap">
            {item.revision}
        </p>
    </div>
{/if}
{#if item.total > 1}
    <div
        class="sticky bottom-0 flex flex-wrap items-center justify-between gap-2 border-t bg-card pt-3 pb-1"
    >
        <Button
            variant="outline"
            disabled={busy || item.index === 0}
            onclick={() =>
                inspect({
                    model: item.model,
                    criterion: item.criterion,
                    index: item.index - 1,
                })}
        >
            Previous reply
        </Button>
        <Button
            disabled={busy || item.index + 1 >= item.total}
            onclick={() =>
                inspect({
                    model: item.model,
                    criterion: item.criterion,
                    index: item.index + 1,
                })}
        >
            Next reply
        </Button>
    </div>
{/if}
