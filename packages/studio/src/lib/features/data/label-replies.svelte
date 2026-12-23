<script lang="ts">
    import { tick } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Textarea } from "#lib/components/ui/textarea/index.js";
    import { Progress } from "#lib/components/ui/progress/index.js";
    import {
        projectLabels,
        type Decision,
        type Labels,
    } from "./upload-labels.ts";
    import { useStudio } from "#lib/state/context.ts";
    import MatchContext from "./match-context.svelte";
    import type { Matches } from "./record-context.ts";
    import DraftReplies from "./draft-replies.svelte";
    import {
        draftModels,
        pendingPrompts,
        type Drafts,
        type DraftResult,
    } from "./reply-drafts.ts";
    import { normalizedValue, type ParsedUpload } from "./upload.ts";

    let {
        source,
        allowPairs,
        requirePairs,
        allowDrafts,
        profile,
        finish,
        mapColumns,
        supplemental = false,
        cancel,
    }: {
        source: Labels;
        allowPairs: boolean;
        requirePairs: boolean;
        allowDrafts: boolean;
        profile: string | undefined;
        finish: (
            data: ParsedUpload,
            pairs: boolean,
            assisted: Set<number>,
        ) => void;
        mapColumns?: () => void;
        supplemental?: boolean;
        cancel: () => void;
    } = $props();
    let history = $state.raw<Decision[]>([]);
    const index = $derived(history.length);
    let paused = $state(false);
    let written = $state("");
    let writing = $state(false);
    let heading = $state<HTMLHeadingElement>();
    const studio = useStudio();
    let drafting = $state(false);
    let importedAssisted = $state(false);
    let drafts = $state.raw<Drafts>({});
    let notice = $state("");
    let matching = $state(false);
    let matched = $state.raw<Matches>();
    const rows = $derived(
        source.rows.map((r, i) => ({
            ...r,
            prompt: matched?.rows[i].prompt ?? r.prompt,
            ...(drafts[r.row] ? { replies: drafts[r.row]!.replies } : {}),
        })),
    );
    // Once even one request is drafted, its exact input must stay fixed.
    const canMatch = $derived(
        !index &&
            !drafting &&
            !written &&
            !writing &&
            !Object.keys(drafts).length,
    );
    const row = $derived(paused ? undefined : rows[index]);
    const groups = $derived(
        new Set(rows.map((r) => r.group ?? normalizedValue(r.prompt))).size,
    );
    const pending = $derived(
        allowDrafts && row && !row.replies && !written.trim() && !writing
            ? pendingPrompts(rows, index)
            : [],
    );
    function closeDrafts(result?: DraftResult) {
        drafting = false;
        if (result) {
            drafts = { ...drafts, ...result.drafts };
            const count = Object.keys(result.drafts).length;
            notice = [
                count
                    ? "Drafts ready for " +
                      count +
                      (count === 1 ? " request." : " requests.")
                    : "",
                result.notice,
            ]
                .filter(Boolean)
                .join(" ");
        }
        void focusRow();
    }
    function review(data: ParsedUpload, paired: boolean) {
        const imported = new Set(
            importedAssisted
                ? source.rows.filter((r) => r.replies).map((r) => r.row)
                : [],
        );
        const assisted = data.inputs.filter(
            (r) => drafts[r.row] || imported.has(r.row),
        );
        finish(data, paired, new Set(assisted.map((r) => r.row)));
    }
    const done = $derived(!row);
    const pairs = $derived(
        done && (source.paired || Object.keys(drafts).length > 0) && allowPairs
            ? projectLabels(rows, history, true)
            : null,
    );
    const answers = $derived(
        done && !requirePairs ? projectLabels(rows, history, false) : null,
    );
    const needsText = $derived(
        !!row && ((!row.replies && !requirePairs) || writing),
    );
    const ready = $derived(
        !!row &&
            needsText &&
            written.trim().length > 0 &&
            projectLabels([row], [{ written }], false).review.rows.length === 1,
    );
    async function focusRow() {
        await tick();
        heading?.focus({ preventScroll: true });
        heading?.scrollIntoView({ block: "nearest" });
    }
    function save(decision: Decision) {
        notice = "";
        history = [...history, decision];
        written = "";
        writing = false;
        void focusRow();
    }
    function back() {
        const last = history.at(-1);
        if (!last) return;
        paused = false;
        history = history.slice(0, -1);
        writing = typeof last === "object";
        written = typeof last === "object" ? last.written : "";
        void focusRow();
    }
</script>

<section
    class="mx-auto mt-5 max-w-3xl space-y-4 rounded-xl border p-4 text-sm sm:p-6"
    aria-label="Create answers"
>
    <div class="flex flex-wrap items-center justify-between gap-3">
        <h3
            bind:this={heading}
            tabindex="-1"
            class="font-semibold outline-none"
            aria-live="polite"
        >
            {#if !source.rows.length}No usable requests
            {:else if matching}Add facts to your requests
            {:else if !row}Review your choices
            {:else}Request {index + 1} of {source.rows.length} · Row {row.row}{/if}
        </h3>
        <div class="flex flex-wrap gap-1">
            {#if mapColumns && !matching && canMatch && !matched}
                <Button size="sm" variant="ghost" onclick={mapColumns}>
                    Map columns
                </Button>
            {/if}
            <Button size="sm" variant="ghost" onclick={cancel}>
                {supplemental
                    ? "Back to situations"
                    : matching
                      ? "Change requests"
                      : "Change file"}
            </Button>
        </div>
    </div>
    {#if row && !matching && !supplemental && groups < 3}
        <p role="status" class="rounded-lg bg-muted p-3 text-sm">
            {groups === 1 ? "1 group" : groups + " groups"}. Saving a dataset
            needs at least 3.
            {#if allowDrafts && draftModels(studio.endpoints).length}Drafts can
                still cost money.{/if}
        </p>
    {/if}
    {#if source.omitted.length}
        <details class="text-xs text-muted-foreground">
            <summary class="cursor-pointer">
                {source.omitted.length}
                {source.omitted.length === 1 ? "row" : "rows"} excluded by data checks
            </summary>
            <p class="mt-1">
                Check for missing or private fields, duplicates, conflicting
                labels and identical replies. Rows {source.omitted.join(", ")}.
            </p>
        </details>
    {/if}
    {#if notice}
        <p
            role="status"
            class="text-xs [overflow-wrap:anywhere] text-muted-foreground"
        >
            {notice}
        </p>
    {/if}
    {#if matching && source.lookup && canMatch}
        <MatchContext
            lookup={source.lookup}
            finish={(result) => {
                matched = result;
                matching = false;
                void focusRow();
            }}
        />
    {:else if drafting && allowDrafts && pending.length}
        <DraftReplies rows={pending} {profile} close={closeDrafts} />
    {:else if row}
        <Progress
            value={index}
            max={source.rows.length}
            aria-label="Requests reviewed"
        />
        <p
            dir="auto"
            class="font-medium [overflow-wrap:anywhere] whitespace-pre-wrap"
        >
            {row.prompt}
        </p>
        <div class="flex flex-wrap gap-2">
            {#if canMatch && source.lookup}
                <Button
                    size="sm"
                    variant="outline"
                    onclick={() => {
                        if (matched) matched = undefined;
                        else matching = true;
                    }}
                >
                    {matched ? "Remove row context" : "Match a second file"}
                </Button>
            {/if}
            {#if pending.length && draftModels(studio.endpoints).length}
                <Button
                    variant="outline"
                    onclick={() => {
                        drafting = true;
                        notice = "";
                    }}
                >
                    Draft replies with a model
                </Button>
            {/if}
        </div>
        {#if row.replies}
            {#if drafts[row.row]}
                <p class="text-xs break-words text-muted-foreground">
                    Both drafts came from {drafts[row.row]?.model}. Check the
                    facts before choosing.
                </p>
            {/if}
            <div class="grid gap-3 sm:grid-cols-2">
                {#each row.replies as reply, side (side)}
                    <div
                        class="flex min-w-0 flex-col gap-3 rounded-lg bg-muted/40 p-3"
                    >
                        <p
                            dir="auto"
                            class="grow [overflow-wrap:anywhere] whitespace-pre-wrap"
                        >
                            {reply}
                        </p>
                        <Button
                            variant="outline"
                            disabled={writing}
                            onclick={() => save(side === 0 ? "a" : "b")}
                        >
                            Choose {side === 0 ? "A" : "B"}
                        </Button>
                        {#if !requirePairs && !writing}
                            <Button
                                size="sm"
                                variant="ghost"
                                onclick={() => {
                                    written = reply;
                                    writing = true;
                                }}
                            >
                                Edit {side === 0 ? "A" : "B"}
                            </Button>
                        {/if}
                    </div>
                {/each}
            </div>
            {#if !writing}
                <div class="flex flex-wrap gap-2">
                    <Button variant="outline" onclick={() => save("tie")}>
                        Both work
                    </Button>
                    <Button variant="outline" onclick={() => save("skip")}>
                        Neither works
                    </Button>
                    {#if !requirePairs}
                        <Button
                            variant="outline"
                            onclick={() => (writing = true)}
                        >
                            Write my own
                        </Button>
                    {/if}
                </div>
                <p class="text-xs text-muted-foreground">
                    A tie or a rejection skips this request. {allowPairs
                        ? "Only a clear choice creates a preference pair."
                        : "Only the selected answer continues."}
                </p>
            {/if}
        {/if}
        {#if !row.replies && requirePairs}
            <p>
                This training draft needs two replies. Save single answers in a
                supervised dataset.
            </p>
            <Button variant="outline" onclick={() => save("skip")}>
                Skip request
            </Button>
        {/if}
        {#if needsText}
            <label class="block font-medium" for="local-reply">
                Your answer
            </label>
            <Textarea
                id="local-reply"
                rows={3}
                maxlength={1000}
                bind:value={written}
                autocomplete="off"
                spellcheck={false}
                placeholder="Leave out private details."
            />
            {#if written.trim() && !ready}<p role="alert">
                    Remove private details or unsupported characters and enter a
                    complete answer.
                </p>{/if}
            <div class="flex flex-wrap gap-2">
                <Button disabled={!ready} onclick={() => save({ written })}>
                    Use answer
                </Button>
                {#if row.replies}
                    <Button
                        variant="ghost"
                        onclick={() => {
                            writing = false;
                            written = "";
                        }}
                    >
                        Cancel edit
                    </Button>
                {:else}
                    <Button variant="outline" onclick={() => save("skip")}>
                        Skip request
                    </Button>
                {/if}
            </div>
        {/if}
    {:else if source.rows.length}
        <p>
            {history.filter((v) => v === "a" || v === "b").length} preferred · {history.filter(
                (v) => typeof v === "object",
            ).length} written · {history.filter(
                (v) => v === "tie" || v === "skip",
            ).length} skipped
        </p>
        {#if paused}
            <p role="status">
                {source.rows.length - index} unreviewed · left out of the dataset
            </p>
        {/if}
        {#if source.paired && source.rows
                .slice(0, index)
                .some((r) => r.replies)}
            <label class="flex items-center gap-2">
                <input type="checkbox" bind:checked={importedAssisted} />
                A model helped draft the reply pairs in my file
            </label>
        {/if}
        {#if requirePairs && !allowPairs}
            <p role="status">
                This training draft needs a workspace that allows preference
                pairs.
            </p>
        {/if}
        {#if answers?.review.skipped.length}
            <p role="status">
                Check duplicate or conflicting requests on rows {answers.review.skipped
                    .map((r) => r.row)
                    .join(", ")}.
            </p>
        {/if}
        <div class="flex flex-wrap gap-2">
            {#if pairs}
                <Button
                    disabled={pairs.review.groups < 3}
                    onclick={() => {
                        if (pairs) review(pairs.parsed, true);
                    }}
                >
                    Review {pairs.review.rows.length} preference {pairs.review
                        .rows.length === 1
                        ? "pair"
                        : "pairs"}
                </Button>
            {/if}
            {#if answers}
                <Button
                    variant={pairs ? "outline" : "default"}
                    disabled={answers.review.groups < (supplemental ? 1 : 3)}
                    onclick={() => {
                        if (answers) review(answers.parsed, false);
                    }}
                >
                    Review {answers.review.rows.length}
                    {answers.review.rows.length === 1 ? "answer" : "answers"}
                </Button>
            {/if}
        </div>
        <p class="text-xs text-muted-foreground">
            {#if supplemental}Only answered follow-ups will be added to
                training.{:else}
                Each dataset needs at least three distinct groups. {pairs &&
                answers
                    ? "Written replies are available for supervised training only."
                    : ""}{/if}
        </p>
    {/if}
    {#if !matching && (!drafting || !allowDrafts)}
        <div class="flex flex-wrap items-center gap-2 border-t pt-3">
            {#if paused}
                <Button
                    variant="outline"
                    size="sm"
                    onclick={() => {
                        paused = false;
                        void focusRow();
                    }}
                >
                    Continue reviewing
                </Button>
            {:else if row && index >= (supplemental ? 1 : 3) && !written.trim() && !writing}
                <Button
                    variant="outline"
                    size="sm"
                    onclick={() => {
                        paused = true;
                        void focusRow();
                    }}
                >
                    Review so far
                </Button>
            {/if}
            {#if index > 0 && !written.trim()}<Button
                    variant="outline"
                    size="sm"
                    onclick={back}
                >
                    Undo last choice
                </Button>{/if}
            <p class="text-xs text-muted-foreground">
                {#if supplemental}
                    Closing this review discards unsaved answers.
                {:else}
                    Your choices stay in this tab until you approve the upload.
                    Closing it clears them.
                {/if}
            </p>
        </div>
    {/if}
</section>
