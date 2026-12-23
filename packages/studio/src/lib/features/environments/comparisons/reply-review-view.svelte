<script lang="ts">
    import { onMount, tick, untrack } from "svelte";
    import { ApiError } from "#lib/api/errors.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Textarea } from "#lib/components/ui/textarea/index.js";
    import { Progress } from "#lib/components/ui/progress/index.js";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openEnvironmentReport } from "../open.ts";
    import {
        criteria,
        type Criterion,
        type Choice,
        type ReviewResult,
        type MissFilter,
        type ReplyContext,
    } from "./reply-review.ts";
    import { reportPath } from "./report-poll.svelte.ts";
    import Results from "./reply-results.svelte";
    import Miss from "./reply-miss.svelte";

    let { detail }: DetailViewProps = $props();
    const studio = useStudio();
    const run = untrack(() => detail.params?.id ?? "");
    const prompts = untrack(() => detail.params?.mode === "prompts");
    const names = untrack(() => detail.params?.models?.split(",") ?? []);
    const models = names.flatMap((first, i) =>
        names.slice(i + 1).map((second) => [first, second]),
    );
    const label = $derived(modelLabels(studio));
    const epoch = untrack(() => studio.epoch);
    const generation = untrack(() => studio.viewGeneration);
    const current = () =>
        studio.connected &&
        studio.epoch === epoch &&
        studio.viewGeneration === generation;
    let selected = $state<string[]>([]);
    let result = $state.raw<ReviewResult | null>(null);
    let choice = $state<Choice | null>(null);
    let ratings = $state<Partial<Record<Criterion, Choice>>>({});
    const rated = $derived(Object.keys(ratings).length);
    let revision = $state("");
    let error = $state("");
    let busy = $state(false);
    let top = $state<HTMLElement>();

    async function load(vote = false, filter?: MissFilter) {
        if (busy || !current() || selected.length !== 2) return;
        const pair = result?.pair;
        const digest = result?.review_digest;
        if (filter && (!digest || vote)) return;
        // Hide the previous reply while rechecking retention on every page.
        if (result?.miss) result = null;
        if (vote && (!pair || !choice)) return;
        busy = true;
        error = "";
        try {
            const card = await studio.post<ReviewResult>(
                (prompts
                    ? "/v1/data/prompt-comparisons/" + run
                    : reportPath(run)) + "/reply-review",
                {
                    models: selected,
                    ...(filter
                        ? { inspect_miss: { ...filter, review_digest: digest } }
                        : {}),
                    ...(vote
                        ? {
                              vote: {
                                  id: pair?.id,
                                  choice,
                                  ...(rated ? { criteria: ratings } : {}),
                                  ...(choice === "neither" && revision.trim()
                                      ? { revision: revision.trim() }
                                      : {}),
                              },
                          }
                        : {}),
                },
            );
            if (!current()) return;
            if (
                card.run_id !== run ||
                card.model_requests_made !== 0 ||
                card.reviewed > card.total ||
                (filter
                    ? !card.miss ||
                      card.pair ||
                      card.reviewed !== card.total ||
                      !card.summary ||
                      card.review_digest !== digest ||
                      card.miss.model !== filter.model ||
                      card.miss.criterion !== filter.criterion ||
                      card.miss.index !== filter.index ||
                      card.miss.total <= filter.index
                    : !!card.miss) ||
                (card.reviewed < card.total && !card.pair) ||
                (card.total > 0 &&
                    card.reviewed === card.total &&
                    !card.summary)
            ) {
                throw new Error();
            }
            result = card;
            choice = null;
            ratings = {};
            revision = "";
            await tick();
            if (current()) {
                top?.focus({ preventScroll: true });
                top?.scrollIntoView({ block: "start" });
            }
        } catch (e) {
            if (!current()) return;
            if (vote && e instanceof ApiError && e.status === 422) {
                error =
                    "Use your own wording and remove private details or unsupported characters.";
            } else {
                result = null;
                choice = null;
                ratings = {};
                revision = "";
                error =
                    e instanceof ApiError && e.status === 409
                        ? filter
                            ? "These results changed. Resume to see the available replies."
                            : "The replies or a saved decision changed. Resume to see the latest pair."
                        : "Couldn’t confirm the review. Resume to check your saved progress.";
            }
        } finally {
            busy = false;
        }
    }

    function inspect(filter: MissFilter) {
        void load(false, filter);
    }

    function start(pair: string[]) {
        selected = pair;
        void load();
    }
    onMount(() => {
        if (models.length === 1) start(models[0]);
    });
</script>

{#snippet context(item: ReplyContext)}
    <div class="space-y-1">
        <p class="text-xs text-muted-foreground">Request</p>
        <p
            dir="auto"
            class="font-medium [overflow-wrap:anywhere] whitespace-pre-wrap"
        >
            {item.prompt}
        </p>
    </div>
    {#if item.observations?.length}
        <section class="min-w-0 space-y-2 rounded-lg border p-3">
            <h4 class="text-xs font-medium text-muted-foreground">
                Recorded tool results
            </h4>
            <ol class="max-h-52 space-y-2 overflow-y-auto">
                {#each item.observations as observation, index (index)}
                    <li class="space-y-1 text-xs [overflow-wrap:anywhere]">
                        <strong class="font-medium">
                            {index + 1}. {observation.tool}
                        </strong>
                        <p dir="auto" class="font-mono whitespace-pre-wrap">
                            {observation.result}
                        </p>
                    </li>
                {/each}
            </ol>
        </section>
    {/if}
{/snippet}

<div class="flex min-w-0 flex-col gap-4 text-sm" aria-busy={busy}>
    {#if !selected.length}
        <p>Choose two models. Their names stay hidden while you review.</p>
        {#each models as pair (pair.join(","))}
            <Button
                variant="outline"
                class="h-auto justify-start py-3 text-left [overflow-wrap:anywhere] whitespace-normal"
                onclick={() => start(pair)}
            >
                {label(pair[0])} vs {label(pair[1])}
            </Button>
        {/each}
    {:else if result}
        {@const card = result}
        <h3
            bind:this={top}
            tabindex="-1"
            class="font-medium [overflow-wrap:anywhere] outline-none"
            aria-live="polite"
        >
            {#if card.pair}
                Reply pair {card.reviewed + 1} of {card.total}
            {:else if card.miss}
                {label(card.miss.model)} · {card.miss.index + 1} of {card.miss
                    .total}
            {:else if card.summary}
                Your results · {card.reviewed} reviewed
            {:else}
                No matching replies left
            {/if}
        </h3>
        {#if card.excluded}
            <p class="text-xs text-muted-foreground">
                {card.excluded}
                {card.excluded === 1 ? "trial excluded" : "trials excluded"}.
                Each pair needs two eligible replies and reviewable context.
            </p>
        {/if}
        {#if card.pair}
            {@const item = card.pair}
            {@const identical = item.a === item.b}
            <Progress
                value={card.reviewed}
                max={card.total}
                aria-label="Reviewed pairs"
            />
            {@render context(item)}
            <div class="grid gap-2 sm:grid-cols-2">
                {#each ["a", "b"] as side (side)}
                    <article class="min-w-0 rounded-lg border bg-muted/25 p-3">
                        <h4
                            class="mb-2 text-xs font-medium text-muted-foreground"
                        >
                            Reply {side.toUpperCase()}
                        </h4>
                        <p
                            dir="auto"
                            class="[overflow-wrap:anywhere] whitespace-pre-wrap"
                        >
                            {side === "a" ? item.a : item.b}
                        </p>
                    </article>
                {/each}
            </div>
            <details class="min-w-0 rounded-lg border px-3 py-2">
                <summary class="cursor-pointer text-sm font-medium">
                    Review checklist
                    <span
                        class="ml-1 text-xs font-normal text-muted-foreground"
                    >
                        {rated ? rated + " rated" : "Optional"}
                    </span>
                </summary>
                <p class="py-2 text-xs text-muted-foreground">
                    Which replies meet each requirement? Skip any that don't
                    apply. Select again to clear.
                </p>
                <div class="divide-y">
                    {#each criteria as check (check.id)}
                        <div
                            role="group"
                            aria-label={check.label}
                            class="flex flex-wrap items-center justify-between gap-2 py-2"
                        >
                            <span class="text-sm">{check.label}</span>
                            <div class="flex flex-wrap gap-1">
                                {#each ["a", "b", "tie", "neither"] as const as option (option)}
                                    {#if !identical || option === "tie" || option === "neither"}
                                        <Button
                                            size="sm"
                                            class="min-w-9"
                                            disabled={busy}
                                            variant={ratings[check.id] ===
                                            option
                                                ? "default"
                                                : "outline"}
                                            aria-pressed={ratings[check.id] ===
                                                option}
                                            onclick={() => {
                                                if (
                                                    ratings[check.id] === option
                                                )
                                                    delete ratings[check.id];
                                                else ratings[check.id] = option;
                                            }}
                                        >
                                            {option === "tie"
                                                ? "Both"
                                                : option === "neither"
                                                  ? "Neither"
                                                  : option.toUpperCase()}
                                        </Button>
                                    {/if}
                                {/each}
                            </div>
                        </div>
                    {/each}
                </div>
            </details>
            <fieldset class="space-y-2" disabled={busy}>
                <legend class="font-medium">
                    {identical
                        ? "The replies match. Would you accept them?"
                        : "Which reply would you use as written?"}
                </legend>
                <div class="grid grid-cols-2 gap-2 sm:flex sm:flex-wrap">
                    {#each ["a", "b", "tie", "neither"] as const as option (option)}
                        {#if !identical || option === "tie" || option === "neither"}
                            <Button
                                variant={choice === option
                                    ? "default"
                                    : "outline"}
                                aria-pressed={choice === option}
                                onclick={() => {
                                    choice = option;
                                    error = "";
                                }}
                            >
                                {option === "tie"
                                    ? "Both work"
                                    : option === "neither"
                                      ? "Neither works"
                                      : "Prefer " + option.toUpperCase()}
                            </Button>
                        {/if}
                    {/each}
                </div>
                {#if choice === "neither"}
                    <label class="block" for="revision">
                        Better reply (optional)
                    </label>
                    <Textarea
                        id="revision"
                        rows={3}
                        maxlength={1000}
                        bind:value={revision}
                        placeholder="Leave out private details."
                    />
                    <p class="text-xs text-muted-foreground">
                        Your edit is for evaluation only. It expires with the
                        first source reply.
                    </p>
                {/if}
            </fieldset>
            <div
                class="sticky bottom-0 flex flex-wrap items-center justify-between gap-2 border-t bg-card pt-3 pb-1"
            >
                <p class="text-xs text-muted-foreground">
                    Votes are final. Pause after any pair.
                </p>
                <Button disabled={busy || !choice} onclick={() => load(true)}>
                    {busy
                        ? "Saving…"
                        : card.reviewed + 1 === card.total
                          ? "Save and see results"
                          : "Save and next"}
                </Button>
            </div>
        {:else if card.miss}
            {@const item = card.miss}
            <Miss {item} {prompts} {inspect} {busy} back={() => load()}>
                {@render context(item)}
            </Miss>
        {:else if card.summary}
            <Results
                summary={card.summary}
                total={card.total}
                {busy}
                inspect={card.review_digest ? inspect : undefined}
            />
            <div class="flex flex-wrap gap-2">
                <Button
                    variant="outline"
                    disabled={busy}
                    onclick={() => load()}
                >
                    Refresh results
                </Button>
                {#if !prompts}<Button
                        variant="outline"
                        onclick={() => openEnvironmentReport(studio, run)}
                    >
                        Open report
                    </Button>{/if}
            </div>
        {:else}
            <p>Check capture permissions and retention for both models.</p>
            {#if !prompts}<Button
                    variant="outline"
                    onclick={() => openEnvironmentReport(studio, run)}
                >
                    Open report
                </Button>{/if}
        {/if}
    {:else if busy}
        <p role="status">Checking saved replies…</p>
    {/if}
    {#if error}
        <p role="alert" class="text-destructive">{error}</p>
        {#if !result}
            <Button variant="outline" disabled={busy} onclick={() => load()}>
                Resume review
            </Button>
        {/if}
    {/if}
</div>
