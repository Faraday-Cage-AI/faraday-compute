<script lang="ts">
    import CheckIcon from "@lucide/svelte/icons/check";
    import { Button } from "#lib/components/ui/button/index.js";
    import ContextPreview from "./context-preview.svelte";
    import type { ContextLookup, Matches } from "./record-context.ts";

    let {
        lookup,
        finish,
        evaluation = false,
    }: {
        lookup: ContextLookup;
        finish: (result?: Matches) => void;
        evaluation?: boolean;
    } = $props();
    let picker = $state<HTMLInputElement>();
    let reading = $state(false);
    let problem = $state("");
    let result = $state.raw<Matches>();
    async function load() {
        const file = picker?.files?.[0];
        if (reading || !file) return;
        picker!.value = "";
        reading = true;
        problem = "";
        result = undefined;
        try {
            if (file.size > 1048576) {
                problem = "Choose a file up to 1 MiB.";
                return;
            }
            const text = await file.text().catch(() => null);
            if (text === null) {
                problem =
                    "Couldn’t read the context file. Choose another file.";
                return;
            }
            result = lookup.match(text, file.name);
        } catch (error) {
            problem =
                error instanceof Error
                    ? error.message
                    : "Check the context file.";
        } finally {
            reading = false;
        }
    }
</script>

<section
    aria-label="Match records"
    class="space-y-3 text-sm [overflow-wrap:anywhere]"
>
    <h3 class="font-medium">
        Match records by <code class="rounded bg-muted px-1.5 py-0.5">
            {lookup.column}
        </code>
    </h3>
    <input
        type="file"
        hidden
        aria-label="Context file"
        accept=".csv,.tsv,.json,.jsonl,.ndjson"
        bind:this={picker}
        onchange={load}
    />
    {#if result}
        <p role="status" class="flex items-center gap-1.5 text-sm">
            <CheckIcon
                class="size-4 shrink-0 text-primary"
                aria-hidden="true"
            />
            <span>
                {result.rows.length}
                {result.rows.length === 1 ? "request" : "requests"} matched{result.unused
                    ? ` · ${result.unused} unused ${result.unused === 1 ? "record" : "records"}`
                    : ""}
            </span>
        </p>
        <ContextPreview rows={result.rows} />
        <p class="text-xs text-muted-foreground">
            {evaluation
                ? "Both models will see the matched facts if you send the prompts."
                : "The matched facts will appear in drafts and saved examples."}
            Check for private details and answers first.
        </p>
    {:else}
        <p class="text-muted-foreground">
            Choose a file with one row per <code>{lookup.column}</code> and a
            <code>context</code> column. Only the context text is added to each request.
        </p>
        <p class="text-xs text-muted-foreground">
            CSV, TSV, JSON or JSONL · Up to 1 MiB · Matched in this browser
        </p>
    {/if}
    {#if problem}<p role="alert" class="text-destructive">{problem}</p>{/if}
    <div class="flex flex-wrap gap-2">
        {#if result}
            <Button onclick={() => finish(result)}>Use matched context</Button>
        {/if}
        <Button
            variant={result ? "outline" : "default"}
            disabled={reading}
            onclick={() => picker?.click()}
        >
            {reading
                ? "Matching…"
                : result
                  ? "Change context file"
                  : "Choose context file"}
        </Button>
        <Button variant="ghost" onclick={() => finish()}>
            Back to requests
        </Button>
    </div>
</section>
