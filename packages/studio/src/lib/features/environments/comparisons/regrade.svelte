<script lang="ts">
    import { NativeSelect } from "#lib/components/ui/native-select/index.js";
    import { Button } from "#lib/components/ui/button/index.js";
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { short, timestamp } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";
    import { openComparisonRequest } from "../open.ts";
    import { reportPath } from "./report-poll.svelte.ts";

    type Grader = "text-v1" | "json-v1" | "label-v1";
    type ScoreRow = {
        model: string;
        before: number;
        after: number;
        graded: number;
    };
    type Scorecard = {
        run_id: string;
        grader: Grader;
        approval_digest: string;
        graded: number;
        excluded: Record<string, number>;
        unavailable_by_reason?: Record<string, number>;
        rows: ScoreRow[];
        matched_rows?: ScoreRow[];
        changes: {
            model: string;
            task_id: string;
            request_id: string;
            reason: keyof typeof reasons;
            repetition: number;
            before: boolean;
            after: boolean;
        }[];
        model_requests_made: number;
    };
    type Review = Scorecard & { history: (Scorecard & { saved_at: string })[] };
    let { id, current }: { id: string; current: () => boolean } = $props();
    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    const reasons = {
        case: "Capitalization",
        whitespace: "Spacing",
        case_and_whitespace: "Capitalization and spacing",
        json_structure: "Equivalent JSON",
        literal_text: "Different text",
    };
    const labels = {
        "label-v1": "Ignore case and extra spaces · v1",
        "text-v1": "Exact text · v1",
        "json-v1": "JSON values and types · v1",
    };
    let grader = $state<Grader>("label-v1");
    let card = $state.raw<Review | null>(null);
    let busy = $state(false);
    let error = $state("");
    const saved = $derived(
        card?.history.some((x) => x.approval_digest === card?.approval_digest),
    );

    async function review(save = false) {
        if (
            busy ||
            !current() ||
            (save && (!card?.graded || card.grader !== grader || saved))
        )
            return;
        const path = reportPath(id) + "/regrades";
        error = "";
        busy = true;
        try {
            const value =
                save && card
                    ? await studio.post<Review>(path, {
                          grader,
                          approved: true,
                          approval_digest: card.approval_digest,
                      })
                    : await studio.api<Review>(path + "?grader=" + grader);
            if (!current()) return;
            if (
                value.run_id !== id ||
                value.grader !== grader ||
                value.model_requests_made !== 0 ||
                (save &&
                    (value.approval_digest !== card?.approval_digest ||
                        !value.history.some(
                            (x) => x.approval_digest === value.approval_digest,
                        )))
            ) {
                throw new Error("Check the saved report and preview again.");
            }
            card = value;
        } catch {
            if (!current()) return;
            card = null;
            error = save
                ? "Check saved scores with a fresh preview. Your approval may have expired."
                : grader === "json-v1"
                  ? "Check that the reference answers are valid JSON or choose a text grader."
                  : "Couldn’t verify the saved answers. Refresh the report and check data permissions.";
        } finally {
            busy = false;
        }
    }
</script>

{#snippet counts(rows: ScoreRow[])}
    <div class="divide-y rounded-lg border">
        {#each rows as row (row.model)}
            <div
                role="group"
                aria-label={row.graded
                    ? `${modelLabel(row.model)}. Previously passed ${row.before}. Now passed ${row.after} of ${row.graded}.`
                    : `${modelLabel(row.model)}. No eligible answers.`}
                class="flex flex-wrap items-center justify-between gap-2 px-3 py-2"
            >
                <span class="font-medium wrap-anywhere">
                    {modelLabel(row.model)}
                </span>
                {#if row.graded}
                    <span class="tabular-nums">
                        {row.before} → <strong>{row.after}</strong> of {row.graded}
                        passed
                    </span>
                {:else}
                    <span class="text-muted-foreground">
                        No eligible answers
                    </span>
                {/if}
            </div>
        {/each}
    </div>
{/snippet}

{#snippet scores(item: Scorecard)}
    {#if item.matched_rows?.length}
        {#if item.matched_rows[0].graded}
            <p class="font-medium">Same tasks and trials across all models</p>
            {@render counts(item.matched_rows)}
        {:else}
            <p>No shared trials. Model scores cannot be compared.</p>
        {/if}
        {#if item.rows.some((r) => r.graded !== item.matched_rows?.[0].graded)}
            <details>
                <summary class="cursor-pointer font-medium">
                    All eligible answers by model
                </summary>
                <p class="my-2 text-xs text-muted-foreground">
                    These include trials with missing answers from other models.
                </p>
                {@render counts(item.rows)}
            </details>
        {/if}
    {:else}
        {@render counts(item.rows)}
    {/if}
    {#if item.changes.length}
        <details>
            <summary class="cursor-pointer font-medium">
                {item.changes.length} changed {item.changes.length === 1
                    ? "score"
                    : "scores"}
            </summary>
            <ul class="mt-1 max-h-52 divide-y overflow-auto">
                {#each item.changes as change (change.request_id)}
                    <li
                        class="flex flex-wrap items-center justify-between gap-2 py-2"
                    >
                        <span class="wrap-anywhere">
                            {modelLabel(change.model)} ·
                            <code title={change.task_id}>
                                {short(change.task_id)}
                            </code>
                            · Trial {change.repetition}
                            <small class="block text-xs text-muted-foreground">
                                {reasons[change.reason]}
                            </small>
                        </span>
                        <Button
                            variant="link"
                            class="h-auto p-0 text-xs"
                            onclick={() =>
                                openComparisonRequest(
                                    studio,
                                    id,
                                    change.request_id,
                                )}
                        >
                            {change.after
                                ? "Missed → Passed"
                                : "Passed → Missed"} · View request
                        </Button>
                    </li>
                {/each}
            </ul>
        </details>
    {:else if item.graded}
        <p>No scores changed.</p>
    {/if}
    {#if item.excluded.delivery_failed}<p>
            {item.excluded.delivery_failed}
            {item.excluded.delivery_failed === 1
                ? "delivery failure"
                : "delivery failures"} excluded.
        </p>{/if}
    {#if item.excluded.unavailable}
        {@const reasons = item.unavailable_by_reason}
        {@const omitted =
            (reasons?.capture_off ?? 0) +
            (reasons?.metadata_only ?? 0) +
            (reasons?.output_excluded ?? 0)}
        <p>
            {item.excluded.unavailable === 1
                ? "1 answer unavailable."
                : item.excluded.unavailable + " answers unavailable."}
            {#if omitted}
                {omitted === 1
                    ? "Output capture was off for 1 answer."
                    : "Output capture was off for " + omitted + " answers."}
            {/if}
            {#if omitted < item.excluded.unavailable}
                Only saved, unredacted answers with current permission can be
                regraded.
            {/if}
        </p>
    {/if}
    {#if item.excluded.no_final_answer || item.excluded.missing}
        <p>
            {(item.excluded.no_final_answer ?? 0) +
                (item.excluded.missing ?? 0)} without a final answer.
        </p>
    {/if}
{/snippet}

<details class="rounded-xl border bg-card">
    <summary class="cursor-pointer px-4 py-3 font-medium">
        Regrade saved answers <span
            class="ml-1 text-xs font-normal text-muted-foreground"
        >
            No model calls
        </span>
    </summary>
    <div class="flex flex-col gap-3 px-4 pb-4 text-sm">
        <div class="flex flex-wrap items-end gap-2">
            <label class="flex min-w-0 flex-1 flex-col gap-1">
                <span class="text-xs text-muted-foreground">Grader</span>
                <NativeSelect
                    aria-label="Grader"
                    disabled={busy}
                    bind:value={grader}
                    onchange={() => {
                        card = null;
                        error = "";
                    }}
                >
                    {#each Object.entries(labels) as [value, label] (value)}
                        <option {value}>{label}</option>
                    {/each}
                </NativeSelect>
            </label>
            <Button disabled={busy} variant="outline" onclick={() => review()}>
                Preview scores
            </Button>
        </div>
        {#if error}<p role="alert" class="text-destructive">{error}</p>{/if}
        {#if busy}<p role="status">Checking saved answers…</p>{/if}
        {#if card}
            {@render scores(card)}
            {#if card.graded}
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <p class="text-xs text-muted-foreground">
                        Original grades stay in this report.
                    </p>
                    {#if saved}
                        <span role="status" class="font-medium">
                            Scorecard saved
                        </span>
                    {:else}
                        <Button disabled={busy} onclick={() => review(true)}>
                            Save scorecard
                        </Button>
                    {/if}
                </div>
            {/if}
            {#if card.history.length}
                <h4 class="border-t pt-3 font-medium">Saved scorecards</h4>
                {#each card.history as entry (entry.approval_digest)}
                    <details class="text-xs">
                        <summary class="cursor-pointer pb-2">
                            {labels[entry.grader]} · {timestamp(entry.saved_at)}
                        </summary>
                        {@render scores(entry)}
                    </details>
                {/each}
            {/if}
        {/if}
    </div>
</details>
