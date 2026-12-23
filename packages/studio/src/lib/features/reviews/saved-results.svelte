<script lang="ts">
    import { onDestroy, onMount, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { short, timestamp } from "#lib/format/index.ts";
    import { modelLabels } from "../inference/model-labels.ts";
    import {
        reviewTime,
        reviewUsd,
        type ReviewResult,
    } from "../environments/comparisons/reply-review.ts";
    import {
        openComparison,
        promptPath,
        type Evaluation,
    } from "./prompt-comparisons.ts";

    type Score = NonNullable<ReviewResult["summary"]>["models"][number] & {
        revision: string;
        endpoint_digest: string;
    };
    const metrics: [string, (score: Score, total: number) => string][] = [
        ["Accepted", (score, total) => score.accepted + " / " + total],
        ["Preferred", (score, total) => score.wins + " / " + total],
        ["Cost", (score) => reviewUsd(score.recorded_usd)],
        ["Cost / accepted", (score) => reviewUsd(score.usd_per_accepted)],
        ["P50", (score) => reviewTime(score.p50_ms)],
        ["P95", (score) => reviewTime(score.p95_ms)],
    ];
    interface Snapshot {
        prompt_set: string;
        prompts: number;
        max_tokens: number;
        items: {
            id: string;
            status: "ready" | "needs_review" | "unavailable" | "incomplete";
            models?: Score[];
        }[];
    }
    let { runs, back }: { runs: Evaluation[]; back: () => void } = $props();
    const studio = useStudio();
    const labels = $derived(modelLabels(studio));
    const epoch = untrack(() => studio.epoch);
    const workspace = untrack(() => studio.workspaceId);
    const current = () =>
        studio.connected &&
        studio.epoch === epoch &&
        studio.workspaceId === workspace;
    let live = true;
    let page = $state(0);
    let busy = $state(false);
    let results = $state.raw<Snapshot | null>(null);
    const pages = $derived(Math.ceil((runs.length - 1) / 4));
    const selected = $derived([
        runs[0],
        ...runs.slice(1 + page * 4, 5 + page * 4),
    ]);
    async function load(index: number) {
        if (busy || !current()) return;
        busy = true;
        results = null;
        page = index;
        const ids = selected.map((r) => r.id);
        try {
            const response = await studio.post<Snapshot>(
                promptPath + "/results",
                { run_ids: ids },
            );
            if (
                live &&
                current() &&
                response.prompt_set === runs[0].prompt_set &&
                response.items.length === ids.length &&
                response.items.every((row, i) => row.id === ids[i])
            ) {
                results = response;
            }
        } catch {
            // Never keep stale scores visible after a failed permission or evidence check.
            results = null;
        } finally {
            busy = false;
        }
    }
    onMount(() => {
        void load(0);
    });
    onDestroy(() => (live = false));
</script>

<div class="flex flex-wrap items-start justify-between gap-2">
    <div class="space-y-1">
        <h3 class="font-medium">Your saved reviews</h3>
        <p class="text-xs text-muted-foreground">
            {runs[0].prompts}
            {runs[0].prompts === 1 ? "request" : "requests"} · {runs[0]
                .evidence_kind} · Set {short(runs[0].prompt_set)}
            {#if results}
                · Up to {results.max_tokens} output tokens{/if}
        </p>
    </div>
    <div class="flex flex-wrap gap-2">
        <Button variant="ghost" size="sm" onclick={back}>Back to runs</Button>
        <Button
            variant="outline"
            size="sm"
            disabled={busy || !current()}
            onclick={() => load(page)}
        >
            Refresh results
        </Button>
    </div>
</div>
{#if busy}
    <p role="status">Checking saved reviews…</p>
{:else if !results || !current()}
    <p role="alert">
        Couldn’t verify these runs. Refresh comparisons and try again.
    </p>
{:else}
    <p class="text-xs text-muted-foreground">
        Accepted includes ties. Preferred counts replies you chose over the
        other model.
    </p>
    {#each results.items as result, index (result.id)}
        {@const run = selected[index]}
        <section class="min-w-0 overflow-hidden rounded-lg border">
            <div
                class="flex flex-wrap items-center justify-between gap-2 bg-muted/40 px-3 py-2"
            >
                <h4 class="text-xs font-medium">
                    Run {short(run.id)} · {timestamp(run.created_at)}
                </h4>
                {#if result.status === "ready" || result.status === "needs_review"}
                    <Button
                        variant="ghost"
                        size="sm"
                        onclick={() =>
                            openComparison(studio, run.id, run.models)}
                    >
                        {result.status === "ready"
                            ? "View results"
                            : "Review pairs"}
                    </Button>
                {/if}
            </div>
            {#if result.status === "ready" && result.models}
                <div class="@container">
                    <table
                        class="block w-full text-xs tabular-nums @3xl:table @3xl:table-fixed @3xl:text-right"
                    >
                        <caption class="sr-only">
                            Results for run {short(run.id)}
                        </caption>
                        <thead
                            class="hidden text-muted-foreground @3xl:table-header-group"
                        >
                            <tr>
                                <th
                                    scope="col"
                                    class="w-[25%] px-3 py-2 text-left font-normal"
                                >
                                    Model
                                </th>
                                {#each metrics as [name] (name)}
                                    <th
                                        scope="col"
                                        class="px-2 py-2 font-normal"
                                    >
                                        {name}
                                    </th>
                                {/each}
                            </tr>
                        </thead>
                        <tbody class="block divide-y @3xl:table-row-group">
                            {#each result.models as score (score.model)}
                                <tr
                                    class="grid grid-cols-2 gap-3 p-3 @md:grid-cols-3 @3xl:table-row @3xl:p-0"
                                >
                                    <th
                                        scope="row"
                                        class="col-span-full text-left font-normal [overflow-wrap:anywhere] @3xl:px-3 @3xl:py-2"
                                    >
                                        <span class="font-medium">
                                            {labels(score.model)}
                                        </span>
                                        <span
                                            class="block text-muted-foreground"
                                        >
                                            {score.revision} · {short(
                                                score.endpoint_digest,
                                            )}
                                        </span>
                                    </th>
                                    {#each metrics as [name, getValue] (name)}
                                        <td
                                            class="min-w-0 [overflow-wrap:anywhere] @3xl:px-2 @3xl:py-2"
                                        >
                                            <span
                                                class="block text-muted-foreground @3xl:hidden"
                                            >
                                                {name}
                                            </span>
                                            <span class="font-medium">
                                                {getValue(
                                                    score,
                                                    results.prompts,
                                                )}
                                            </span>
                                        </td>
                                    {/each}
                                </tr>
                            {/each}
                        </tbody>
                    </table>
                </div>
            {:else}
                <p class="px-3 py-3 text-xs [overflow-wrap:anywhere]">
                    {run.models.map((name) => labels(name)).join(" · ")}.
                    {#if result.status === "needs_review"}
                        Finish your review, then refresh results.
                    {:else if result.status === "incomplete"}
                        The run is incomplete.
                    {:else}
                        At least one reply is no longer eligible. Scores are
                        hidden for this run.
                    {/if}
                </p>
            {/if}
        </section>
    {/each}
    {#if pages > 1}
        <div class="flex flex-wrap items-center justify-between gap-2 text-xs">
            <Button
                size="sm"
                variant="outline"
                disabled={!page}
                onclick={() => load(page - 1)}
            >
                Previous runs
            </Button>
            <span>Page {page + 1} of {pages} · First run stays in view</span>
            <Button
                size="sm"
                variant="outline"
                disabled={page + 1 >= pages}
                onclick={() => load(page + 1)}
            >
                Next runs
            </Button>
        </div>
    {/if}
    <p class="text-xs text-muted-foreground">
        Costs include all requests. A dash means missing data or no accepted
        replies. Refreshing makes no model calls.
    </p>
{/if}
