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
    import type { Choice, ReviewResult } from "./reply-review.ts";
    import { reportPath } from "./report-poll.svelte.ts";
    import Results from "./reply-results.svelte";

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
    let revision = $state("");
    let error = $state("");
    let busy = $state(false);
    let top = $state<HTMLElement>();

    async function load(vote = false) {
        if (busy || !current() || selected.length !== 2) return;
        const pair = result?.pair;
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
                    ...(vote
                        ? {
                              vote: {
                                  id: pair?.id,
                                  choice,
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
                (card.reviewed < card.total && !card.pair) ||
                (card.total > 0 &&
                    card.reviewed === card.total &&
                    !card.summary)
            ) {
                throw new Error();
            }
            result = card;
            choice = null;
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
                revision = "";
                error =
                    e instanceof ApiError && e.status === 409
                        ? "The replies or a saved decision changed. Resume to see the latest pair."
                        : "Couldn’t confirm the review. Resume to check your saved progress.";
            }
        } finally {
            busy = false;
        }
    }

    function start(pair: string[]) {
        selected = pair;
        void load();
    }
    onMount(() => {
        if (models.length === 1) start(models[0]);
    });
</script>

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
            class="font-medium outline-none"
            aria-live="polite"
        >
            {#if card.pair}
                Reply pair {card.reviewed + 1} of {card.total}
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
                            <li
                                class="space-y-1 text-xs [overflow-wrap:anywhere]"
                            >
                                <strong class="font-medium">
                                    {index + 1}. {observation.tool}
                                </strong>
                                <p
                                    dir="auto"
                                    class="font-mono whitespace-pre-wrap"
                                >
                                    {observation.result}
                                </p>
                            </li>
                        {/each}
                    </ol>
                </section>
            {/if}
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
            <div class="flex flex-wrap items-center justify-between gap-2">
                <p class="text-xs text-muted-foreground">
                    Votes are final. You can pause between pairs.
                </p>
                <Button disabled={busy || !choice} onclick={() => load(true)}>
                    {busy
                        ? "Saving…"
                        : card.reviewed + 1 === card.total
                          ? "Save and see results"
                          : "Save and next"}
                </Button>
            </div>
        {:else if card.summary}
            <Results summary={card.summary} total={card.total} />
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
