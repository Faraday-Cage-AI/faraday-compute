<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { readChecks, type Validation } from "./trial-checks.ts";
    import type { Addition } from "./trial-revision.ts";

    let {
        cases,
        disabled,
        synthetic,
        onchange,
        validation,
    }: {
        cases: Addition[] | null;
        disabled: boolean;
        synthetic: boolean;
        onchange: (rows: Addition[] | null) => void;
        validation?: Validation;
    } = $props();
    // Review regressions first, then remaining misses, fixes and stable successes.
    function priority(row: Validation["outcomes"][number]) {
        return row.candidate_correct
            ? row.baseline_correct
                ? 3
                : 2
            : row.baseline_correct
              ? 0
              : 1;
    }
    const ordered = $derived(
        [...(validation?.outcomes ?? [])].sort(
            (a, b) => priority(a) - priority(b),
        ),
    );
    let problem = $state("");
    let selection = $state("");
    let request = 0;
    onDestroy(() => {
        request++;
    });
    async function load(file: File) {
        const current = ++request;
        selection = file.name;
        problem = "";
        onchange(null);
        try {
            if (file.size > 1048576) throw new Error("Use a file up to 1 MiB.");
            const parsed = readChecks(await file.text(), file.name, synthetic);
            if (current === request) onchange(parsed);
        } catch (err) {
            if (current === request)
                problem =
                    err instanceof Error
                        ? err.message
                        : "Check the selected file.";
        }
    }
    function clear() {
        request++;
        problem = selection = "";
        onchange([]);
    }
</script>

{#if validation}
    <div
        class="grid min-w-0 gap-2 rounded-md border p-3"
        role="region"
        aria-label="Fresh case results"
    >
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h5 class="font-medium">Fresh cases</h5>
            <span class="text-xs text-muted-foreground">
                Evaluation only · Temporary
            </span>
        </div>
        <div class="flex flex-wrap items-center gap-x-4 gap-y-1 tabular-nums">
            <p class="text-lg font-medium">
                {validation.before}/{validation.count} → {validation.after}/{validation.count}
            </p>
            <span class="text-xs text-success">{validation.fixed} fixed</span>
            <span
                class={validation.regressed
                    ? "text-xs text-destructive"
                    : "text-xs text-muted-foreground"}
            >
                {validation.regressed} new {validation.regressed === 1
                    ? "error"
                    : "errors"}
            </span>
        </div>
        <details class="min-w-0 text-xs">
            <summary class="cursor-pointer font-medium">
                Review fresh predictions ({validation.count})
            </summary>
            <ol class="mt-2 max-h-72 divide-y overflow-auto">
                {#each ordered as row, i (i)}
                    <li class="grid gap-1 py-2 wrap-anywhere">
                        <span
                            class={row.candidate_correct
                                ? "text-success"
                                : "text-destructive"}
                        >
                            {row.candidate_correct
                                ? row.baseline_correct
                                    ? "Both correct"
                                    : "Fixed"
                                : row.baseline_correct
                                  ? "New error"
                                  : "Both missed"}
                        </span>
                        <span>{row.input}</span>
                        <code>
                            {row.baseline ?? "No answer"} → {row.candidate ??
                                "No answer"}
                        </code>
                        <span>Expected · {row.expected}</span>
                    </li>
                {/each}
            </ol>
        </details>
    </div>
{:else}
    <div class="grid min-w-0 gap-2 rounded-md bg-muted/50 p-3 text-xs">
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h5 class="text-sm font-medium">Test on fresh cases</h5>
            <div class="flex flex-wrap items-center gap-2">
                {#if selection || cases?.length}<Button
                        size="sm"
                        variant="ghost"
                        {disabled}
                        onclick={clear}
                    >
                        Clear file
                    </Button>{/if}
                <label
                    class="cursor-pointer rounded-md border bg-background px-3 py-2 font-medium focus-within:ring-2 hover:bg-accent"
                >
                    {selection || cases?.length ? "Replace file" : "Add file"}
                    <input
                        class="sr-only"
                        type="file"
                        aria-label="Fresh cases file"
                        accept=".csv,.tsv,.json,.jsonl,.ndjson"
                        {disabled}
                        onchange={(event) => {
                            const node = event.currentTarget;
                            const file = node.files?.[0];
                            node.value = "";
                            if (file) void load(file);
                        }}
                    />
                </label>
            </div>
        </div>
        {#if cases?.length}
            <details>
                <summary class="cursor-pointer font-medium wrap-anywhere">
                    {selection || "Fresh cases"} · Review {cases.length}
                    {cases.length === 1 ? "case" : "cases"}
                </summary>
                <ol class="max-h-48 divide-y overflow-auto">
                    {#each cases as row (row.prompt)}
                        <li class="grid gap-1 py-2 wrap-anywhere">
                            <span>{row.prompt}</span><span>
                                Expected · {row.answer}
                            </span>
                        </li>
                    {/each}
                </ol>
            </details>
        {:else if problem}
            <p role="alert" class="text-destructive">{problem}</p>
        {:else if cases === null}
            <p role="status">Checking file…</p>
        {:else}
            <p class="leading-relaxed text-muted-foreground">
                Optional · Up to 64 {synthetic ? "synthetic" : "approved"} cases in
                CSV, TSV, JSON or JSONL. Include {synthetic
                    ? "input and answer"
                    : "input, answer and group ID"} columns.
            </p>
        {/if}
        <p class="text-muted-foreground">
            Only for this comparison. These cases stay out of training and saved
            datasets.
        </p>
    </div>
{/if}
