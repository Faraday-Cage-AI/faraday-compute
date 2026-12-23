<script lang="ts">
    import { droppedSource, type UploadSource } from "./erp-files.ts";
    import type { Recipe, PracticeRecipe } from "./synthetic.ts";
    import SyntheticGenerator from "./synthetic-generator.svelte";
    import MediaImport from "./media-import.svelte";
    import { isMedia, mediaAccept } from "./media-manifest.ts";
    import FieldDrawing from "#lib/components/studio/field-drawing.svelte";
    import SheetIcon from "@lucide/svelte/icons/sheet";
    import BoxesIcon from "@lucide/svelte/icons/boxes";
    import MessagesIcon from "@lucide/svelte/icons/messages-square";
    import ArrowRightIcon from "@lucide/svelte/icons/arrow-right";
    import {
        practiceOrders,
        practiceStock,
        practiceFeedback,
    } from "./upload.ts";
    let {
        busy,
        feedback,
        canUseMediaPairs = feedback,
        initialPaste,
        generate,
        pick,
        readFile,
        load,
    }: {
        busy: boolean;
        feedback: boolean;
        canUseMediaPairs?: boolean;
        initialPaste: boolean;
        generate: boolean;
        readFile: (source: UploadSource) => void;
        pick: (e: Event & { currentTarget: HTMLInputElement }) => void;
        load: (
            content: string,
            file: string,
            practice: boolean,
            recipe?: Recipe | PracticeRecipe,
        ) => void;
    } = $props();

    const uid = $props.id();
    let media = $state<ReturnType<typeof MediaImport>>();

    function collectMedia(files: FileList | null) {
        const selected = Array.from(files ?? []);
        if (!selected.some(isMedia)) return false;
        void media?.start(selected);
        return true;
    }
    let text = $state("");
    function paste() {
        const data = text.trim();
        if (!data || busy) return;
        const extension = data.startsWith("[")
            ? "json"
            : data.startsWith("{")
              ? "jsonl"
              : data.split("\n")[0].includes("\t")
                ? "tsv"
                : "csv";
        load(data, "pasted." + extension, false);
    }
    const samples = [
        {
            label: "Try a messy sample",
            detail: "65 orders with duplicates and missing answers",
            icon: SheetIcon,
            file: "orders.csv",
            generate: practiceOrders,
        },
        {
            label: "Try stock decisions",
            detail: "Combine inventory fields into one input",
            icon: BoxesIcon,
            file: "stock.csv",
            generate: practiceStock,
        },
        {
            label: "Try feedback pairs",
            detail: "Learn from approved and rejected replies",
            icon: MessagesIcon,
            file: "routing.json",
            generate: practiceFeedback,
        },
    ];
</script>

{#snippet pasteRows()}
    <label class="mt-3 block text-sm text-muted-foreground">
        Paste rows with column names, a JSON array or JSONL.
        <textarea
            rows={initialPaste ? 10 : 5}
            onkeydown={(event) => {
                if (
                    event.key === "Enter" &&
                    (event.ctrlKey || event.metaKey) &&
                    !event.isComposing
                ) {
                    event.preventDefault();
                    paste();
                }
            }}
            spellcheck="false"
            autocapitalize="off"
            autocomplete="off"
            autocorrect="off"
            class="mt-3 block w-full rounded-xl border bg-background p-4 font-mono text-sm leading-relaxed text-foreground focus-visible:ring-2 focus-visible:ring-ring"
            bind:value={text}
            disabled={busy}
            placeholder="ID,Question,Answer&#10;1,Status of order 42?,Ready"
        ></textarea>
    </label>
    <div class="mt-3 flex flex-wrap items-center justify-between gap-3">
        <span class="text-xs text-muted-foreground">
            Review in your browser before saving.
        </span>
        <button
            aria-keyshortcuts="Meta+Enter Control+Enter"
            type="button"
            class="inline-flex cursor-pointer items-center gap-3 rounded-full bg-primary px-5 py-2.5 text-sm font-medium text-primary-foreground disabled:cursor-default disabled:opacity-50"
            disabled={busy || !text.trim()}
            onclick={paste}
        >
            Review pasted rows <span
                aria-hidden="true"
                class="hidden text-xs sm:inline"
            >
                ⌘ ↵
            </span>
        </button>
    </div>
{/snippet}
{#if generate}
    <SyntheticGenerator {busy} {load} {feedback} startOpen />
{:else if initialPaste}
    {@render pasteRows()}
{:else}
    <p class="mt-1 text-sm text-muted-foreground">
        Choose examples with approved answers. Review in your browser before
        saving.
    </p>
    <label
        class="group relative mt-6 flex min-h-52 flex-col items-center justify-center rounded-2xl border border-dashed border-foreground/20 bg-muted/45 p-6 text-center transition-colors focus-within:ring-2 focus-within:ring-ring hover:border-primary/60 hover:bg-primary/5"
    >
        <FieldDrawing kind="files" />
        <span class="text-base font-semibold">
            Drop files here or <span class="text-primary group-hover:underline">
                browse
            </span>
        </span>
        <span class="mt-1 text-sm text-muted-foreground">
            CSV, TSV, JSON or JSONL · 1 MiB · 1,000 rows
        </span>
        <span class="mt-1 text-xs text-muted-foreground">
            Or choose documents, images and recordings together
        </span>
        <input
            id="training-export"
            type="file"
            aria-label="CSV, TSV, JSON or JSONL · 1 MiB · 1,000 rows, or media files"
            class="absolute inset-0 h-full w-full cursor-pointer opacity-0"
            multiple
            accept={".csv,.tsv,.json,.jsonl,.ndjson,.zip," + mediaAccept}
            ondragover={(event) => event.preventDefault()}
            ondrop={(event) => {
                event.preventDefault();
                event.stopPropagation();
                if (
                    !busy &&
                    event.dataTransfer &&
                    !collectMedia(event.dataTransfer.files)
                )
                    readFile(droppedSource(event.dataTransfer) ?? []);
            }}
            onchange={(event) => {
                const input = event.currentTarget;
                if (collectMedia(input.files)) input.value = "";
                else if ((input.files?.length ?? 0) > 1) {
                    input.value = "";
                    readFile([]);
                } else pick(event);
            }}
            disabled={busy}
        />
    </label>
    <div class="mt-3 flex flex-wrap items-center gap-x-3 gap-y-2 text-sm">
        <label
            class="relative cursor-pointer rounded-lg border px-3 py-2 font-medium focus-within:ring-2 focus-within:ring-ring hover:bg-muted"
        >
            Choose ERP-Bench folder
            <input
                aria-label="Choose ERP-Bench folder"
                type="file"
                webkitdirectory
                multiple
                class="absolute inset-0 h-full w-full cursor-pointer opacity-0"
                onchange={pick}
                disabled={busy}
            />
        </label>
        <span class="text-xs text-muted-foreground">
            Or drop the folder or ZIP above · ZIP up to 64 MiB
        </span>
    </div>
    <p class="mt-3 text-xs text-muted-foreground">
        No approved answers yet? Use <code>prompt</code> and <code>group</code>.
        Add <code>reply_a</code> and <code>reply_b</code> to compare two options.
    </p>
    <MediaImport bind:this={media} {busy} {load} pairs={canUseMediaPairs} />
    <details class="mt-4 rounded-xl border p-4 text-sm">
        <summary class="cursor-pointer font-medium">
            Paste a table or JSON
        </summary>
        {@render pasteRows()}
    </details>
    <SyntheticGenerator {busy} {load} {feedback} />
    <h3 class="mt-6 mb-3 text-sm font-medium">Start with sample data</h3>
    <div class={["grid gap-3 sm:grid-cols-2", feedback && "lg:grid-cols-3"]}>
        {#each samples.slice(0, feedback ? 3 : 2) as sample (sample.file)}
            {@const Icon = sample.icon}
            <button
                class="group flex cursor-pointer items-center gap-3 rounded-lg border p-4 text-left transition-colors hover:border-primary/50 hover:bg-muted/40 focus-visible:ring-2 focus-visible:ring-ring"
                type="button"
                aria-describedby={uid + sample.file}
                disabled={busy}
                onclick={() => load(sample.generate(), sample.file, true)}
            >
                <Icon class="size-5 shrink-0 text-primary" />
                <span class="flex-1 text-sm">
                    <span class="block font-medium">{sample.label}</span>
                    <span
                        id={uid + sample.file}
                        aria-hidden="true"
                        class="mt-1 block text-xs text-muted-foreground"
                    >
                        {sample.detail}
                    </span>
                </span>
                <ArrowRightIcon
                    class="size-4 shrink-0 text-muted-foreground group-hover:text-primary"
                />
            </button>
        {/each}
    </div>
{/if}
