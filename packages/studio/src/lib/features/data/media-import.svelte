<script lang="ts">
    import { onDestroy, tick } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { extractMedia } from "./media-extract.ts";
    import { maskContact } from "./upload.ts";
    import {
        matchMedia,
        mediaAccept,
        reviewMedia,
        type MediaRow,
    } from "./media-manifest.ts";

    let {
        busy,
        pairs,
        load,
    }: {
        busy: boolean;
        pairs: boolean;
        load: (text: string, file: string, practice: boolean) => void;
    } = $props();

    let open = $state(false);
    let summary: HTMLElement;
    let running = $state<AbortController | null>(null);
    let rows = $state<MediaRow[]>([]);
    let unused = $state<number[]>([]);
    let omitUnused = $state(false);
    let paired = $state(false);
    let requiredPairs = $state(false);
    let error = $state("");
    const processed = $derived(
        rows.filter((r) => r.state === "Processed").length,
    );
    const review = $derived(reviewMedia(rows, paired));
    const blocked = $derived(
        busy ||
            !!running ||
            !!error ||
            !!review.problem ||
            (paired && !pairs) ||
            (unused.length > 0 && !omitUnused),
    );
    const inputClass =
        "mt-1 block w-full rounded-md border bg-background p-2 text-sm font-normal text-foreground focus-visible:ring-2 focus-visible:ring-ring";

    onDestroy(() => running?.abort());

    function maskInputs() {
        for (const row of rows) {
            if (row.included) row.prompt = maskContact(row.prompt);
        }
    }

    function cancel() {
        running?.abort();
        running = null;
        for (const row of rows) {
            if (row.state !== "Processed") row.state = "Cancelled";
        }
    }
    function clear() {
        cancel();
        error = "";
        rows = [];
        unused = [];
        omitUnused = false;
        paired = requiredPairs = false;
    }

    export async function start(selection: File[]) {
        if (busy || !selection.length) return;
        clear();
        open = true;
        const controller = new AbortController();
        const { signal } = controller;
        running = controller;
        try {
            await tick();
            if (signal.aborted) return;
            summary.focus();
            const labels = selection.filter((f) => /\.csv$/i.test(f.name));
            if (labels.length > 1 || labels[0]?.size > 1048576)
                throw new Error("Choose up to one labels CSV under 1 MiB.");
            const files = selection.filter((f) => f !== labels[0]);
            const csv = await labels[0]?.text();
            if (signal.aborted) return;
            const matched = matchMedia(files, csv);
            if (matched.paired && !pairs)
                throw new Error(
                    "This workspace cannot train on company preference pairs. To use approved answers only, remove the rejected column and select the files again.",
                );
            rows = matched.rows;
            unused = matched.unused;
            paired = requiredPairs = matched.paired;

            // Keep only one decoder active. Edits and labels stay in this tab.
            for (const [index, file] of files.entries()) {
                if (signal.aborted) return;
                const row = rows[index];
                row.state = "Reading";
                try {
                    const text = await extractMedia(file, signal);
                    if (signal.aborted) return;
                    row.prompt = text.trim();
                    if (!row.prompt) row.error = "No text found.";
                } catch (cause) {
                    if (signal.aborted) return;
                    row.error =
                        cause instanceof Error
                            ? cause.message
                            : "Could not read this file.";
                }
                row.state = "Processed";
            }
        } catch (cause) {
            if (!signal.aborted)
                error =
                    cause instanceof Error
                        ? cause.message
                        : "Could not read the labels CSV.";
        } finally {
            if (!signal.aborted) running = null;
        }
    }
</script>

<details class="mt-4 min-w-0 rounded-xl border p-4 text-sm" bind:open>
    <summary bind:this={summary} class="cursor-pointer font-medium">
        Documents, images, audio or video
    </summary>
    <p class="mt-3 text-muted-foreground">
        Read PDFs and TXT, recognize English text in images or transcribe
        English audio, including video soundtracks. Only reviewed text is saved.
    </p>
    <p class="mt-2 text-xs leading-relaxed text-muted-foreground">
        Select up to 50 files, 32 MiB each. Use up to 24 PDF pages, 24 MP per
        image and 6 minutes of audio per file. Add a labels CSV in the same
        selection or enter answers here.
    </p>
    <div class="mt-3 flex flex-wrap items-center gap-3">
        <label
            class="relative cursor-pointer rounded-lg border px-3 py-2 font-medium focus-within:ring-2 focus-within:ring-ring hover:bg-muted"
        >
            Choose files
            <input
                id="training-media"
                type="file"
                multiple
                accept={mediaAccept + ",.csv"}
                aria-label="Choose media files and optional labels CSV"
                class="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                disabled={busy || !!running}
                onchange={(event) => {
                    const el = event.currentTarget;
                    void start(Array.from(el.files ?? []));
                    el.value = "";
                }}
            />
        </label>
        <span class="text-xs text-muted-foreground">
            <code>file,group,answer</code>
            {#if pairs}
                · optional <code>rejected</code>{/if}
        </span>
        {#if running}
            <Button size="sm" variant="outline" onclick={cancel}>
                Cancel extraction
            </Button>
        {:else if rows.length}
            <Button size="sm" variant="ghost" disabled={busy} onclick={clear}>
                Clear files
            </Button>
        {/if}
    </div>
    {#if error}<p class="mt-3 text-destructive" role="alert">{error}</p>{/if}
    {#if rows.length}
        <div class="mt-4 flex flex-wrap items-center justify-between gap-2">
            <p role="status" class="font-medium">
                {#if running}
                    Reading locally · {processed} of {rows.length} files processed
                {:else}
                    {review.included} of {rows.length} selected · {review.groups}
                    groups
                    {#if review.suggestions.size}
                        · {review.suggestions.size} similar {review.suggestions
                            .size === 1
                            ? "input"
                            : "inputs"} to compare
                    {/if}
                {/if}
            </p>
            {#if pairs}
                <label class="flex items-center gap-2 text-xs">
                    <input
                        type="checkbox"
                        bind:checked={paired}
                        disabled={busy ||
                            requiredPairs ||
                            rows.some((row) => !!row.rejected.trim())}
                    />
                    Include rejected answers
                </label>
            {/if}
        </div>
        {#if running}
            <progress
                aria-label="Files processed"
                class="mt-1 h-1 w-full accent-primary"
                max={rows.length}
                value={processed}
            ></progress>
        {/if}
        <p class="my-2 text-xs text-muted-foreground">
            Check each input and answer. Use the same group for files from one
            case to keep them together in training or evaluation.
        </p>
        {#if !running && review.contacts}
            <div class="my-2 flex flex-wrap items-center gap-2 text-xs">
                <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onclick={maskInputs}
                >
                    Mask contact details
                </Button>
                <span>
                    Remove detected emails and phone numbers from extracted
                    text.
                </span>
            </div>
        {/if}
        {#if unused.length}
            <label
                class="my-3 flex items-start gap-2 rounded-lg border p-3 text-xs"
            >
                <input
                    type="checkbox"
                    class="mt-0.5"
                    bind:checked={omitUnused}
                    disabled={busy}
                />
                <span class="min-w-0 wrap-anywhere">
                    Skip {unused.length} unmatched or blank duplicate CSV {unused.length ===
                    1
                        ? "row"
                        : "rows"} ({unused.join(", ")})
                </span>
            </label>
        {/if}
        <ul class="max-h-[48dvh] divide-y overflow-y-auto rounded-lg border">
            {#each rows as row, i (row.name)}
                {@const issue = review.issues.get(i)}
                {@const match = review.suggestions.get(i)}
                {@const waiting =
                    row.state === "Reading" || row.state === "Queued"}
                <li class="min-w-0 p-3">
                    <div
                        class="flex flex-wrap items-center justify-between gap-2"
                    >
                        <label
                            class="flex min-w-0 items-center gap-2 font-medium wrap-anywhere"
                        >
                            <input
                                type="checkbox"
                                aria-label={"Include " + row.name}
                                bind:checked={row.included}
                                disabled={busy || waiting}
                            />
                            {row.name}
                        </label>
                        <span class="text-xs text-muted-foreground">
                            {#if !row.included}Excluded
                            {:else if waiting}
                                {row.state}
                            {:else if !row.prompt.trim() && row.state === "Cancelled"}Cancelled
                            {:else if issue === "Duplicate question"}Duplicate ·
                                kept once
                            {:else if issue}<span class="text-destructive">
                                    {issue}
                                </span>
                            {:else}Ready{/if}
                        </span>
                    </div>
                    {#if row.included && !waiting}
                        {#if issue === "Field too long"}
                            <p class="mt-2 text-xs text-destructive">
                                Use up to 4,000 characters of input and 1,000
                                per answer or group.
                            </p>
                        {/if}
                        {#if row.error && !row.prompt.trim()}
                            <p class="mt-2 text-xs text-destructive">
                                {row.error} Enter text or exclude this file.
                            </p>
                        {/if}
                        <fieldset
                            disabled={busy}
                            class="mt-2 grid min-w-0 gap-2 text-xs font-medium sm:grid-cols-2"
                        >
                            <label class="min-w-0 sm:col-span-2">
                                Extracted text
                                <textarea
                                    rows="2"
                                    class={inputClass}
                                    autocomplete="off"
                                    spellcheck="false"
                                    aria-label={"Extracted text for " +
                                        row.name}
                                    bind:value={row.prompt}></textarea>
                            </label>
                            {#if !running && match !== undefined}
                                {@const source = rows[match]}
                                <details
                                    class="min-w-0 rounded-lg border bg-muted/40 px-3 py-2 sm:col-span-2"
                                >
                                    <summary
                                        class="cursor-pointer wrap-anywhere"
                                    >
                                        Slight wording difference · Compare with {source.name}
                                    </summary>
                                    <p
                                        class="my-2 font-normal wrap-anywhere whitespace-pre-wrap"
                                    >
                                        {source.prompt}
                                    </p>
                                    <Button
                                        size="sm"
                                        variant="outline"
                                        aria-label={"Use text from " +
                                            source.name +
                                            " for " +
                                            row.name}
                                        onclick={() =>
                                            (row.prompt = source.prompt)}
                                    >
                                        Use this text
                                    </Button>
                                </details>
                            {/if}
                            <label class="min-w-0">
                                Group
                                <textarea
                                    rows="1"
                                    class={inputClass}
                                    autocomplete="off"
                                    spellcheck="false"
                                    aria-label={"Group for " + row.name}
                                    bind:value={row.group}></textarea>
                            </label>
                            <label class="min-w-0">
                                Approved answer
                                <textarea
                                    rows="1"
                                    class={inputClass}
                                    autocomplete="off"
                                    spellcheck="false"
                                    aria-label={"Approved answer for " +
                                        row.name}
                                    bind:value={row.answer}></textarea>
                            </label>
                            {#if paired}
                                <label class="min-w-0 sm:col-span-2">
                                    Rejected answer
                                    <textarea
                                        rows="1"
                                        class={inputClass}
                                        autocomplete="off"
                                        spellcheck="false"
                                        aria-label={"Rejected answer for " +
                                            row.name}
                                        bind:value={row.rejected}></textarea>
                                </label>
                            {/if}
                        </fieldset>
                    {/if}
                </li>
            {/each}
        </ul>
        <div class="mt-3 flex flex-wrap items-center justify-between gap-2">
            <span class="text-xs text-muted-foreground">
                {#if !running}{review.problem ||
                        "Review privacy and duplicates next."}{/if}
            </span>
            <Button
                disabled={blocked}
                onclick={() => {
                    if (!blocked) load(review.jsonl, "media.jsonl", false);
                }}
            >
                Review extracted rows
            </Button>
        </div>
    {/if}
</details>
