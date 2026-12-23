<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import ContextPreview from "./context-preview.svelte";
    import { independent, type ParsedUpload, type Mapping } from "./upload.ts";
    import { mapRequests, requestField, type Labels } from "./upload-labels.ts";

    let {
        source,
        mapping,
        disabled,
        choose,
    }: {
        source: ParsedUpload;
        mapping: Mapping;
        disabled: boolean;
        choose: (labels: Labels) => void;
    } = $props();

    const single = $derived(source.columns.length === 1);
    const prompt = $derived(single ? source.columns[0] : mapping.prompt);
    const group = $derived(single ? independent : mapping.group);
    const options = $derived(
        source.columns.filter(
            (c) => c !== prompt && c !== group && requestField(c),
        ),
    );
    let facts = $state("");
    const queue = $derived(mapRequests(source, prompt, group, facts));
    const blocked = $derived(
        queue?.context && "blocked" in queue.context
            ? queue.context.blocked
            : undefined,
    );
    const rows = $derived(
        queue?.context && "rows" in queue.context
            ? queue.context.rows
            : (queue?.rows ?? []),
    );
    const issue = $derived.by(() => {
        if (!prompt) return "Choose the column that contains each request.";
        if (!requestField(prompt))
            return "Use request text as the primary input. Leave IDs and answers out.";
        if (!group)
            return "Group related requests by case ID or select “Each question is independent”.";
        if (!queue)
            return "Use a separate case ID for grouping. Leave answers and facts out of the ID.";
        if (!rows.length)
            return "No usable requests. Check for missing text, missing IDs or private details.";
        if (blocked)
            return (
                "Check the facts on row " +
                blocked +
                ". Select a different column or continue without facts."
            );
        return "";
    });
    function start() {
        if (!queue || issue || disabled) return;
        choose({
            paired: false,
            rows,
            omitted: queue.omitted,
            lookup: queue.lookup,
        });
    }
</script>

<section aria-label="Prepare requests" class="space-y-4 text-sm">
    <div class="space-y-1">
        <h3 class="font-semibold">Review requests</h3>
        <p class="text-muted-foreground">
            {single
                ? "Use this file if each question stands alone. For related requests, add a case ID column."
                : "Check what the model would see. Leave out answers and private details."}
        </p>
    </div>
    {#if options.length && prompt && group}
        <label class="block font-medium">
            Supporting facts <span class="font-normal text-muted-foreground">
                · Optional
            </span>
            <select
                class="mt-1 block h-10 w-full min-w-0 truncate rounded-lg border bg-background px-2 text-sm font-normal focus-visible:ring-2 focus-visible:ring-ring sm:h-9"
                bind:value={facts}
                {disabled}
            >
                <option value="">None</option>
                {#each options as column (column)}<option value={column}>
                        {column}
                    </option>{/each}
            </select>
        </label>
    {/if}
    {#if issue}
        <p role="status" class="text-muted-foreground">{issue}</p>
    {:else}
        <div class="space-y-2">
            <p class="text-xs text-muted-foreground">
                {rows.length}
                {rows.length === 1 ? "request" : "requests"} · Preview in this browser
            </p>
            {#key rows}<ContextPreview {rows} />{/key}
        </div>
    {/if}
    {#if queue?.omitted.length}
        <details class="text-xs [overflow-wrap:anywhere] text-muted-foreground">
            <summary class="cursor-pointer">
                {queue.omitted.length} excluded · Check rows
            </summary>
            <p class="mt-1">
                Missing, invalid or sensitive fields on rows {queue.omitted.join(
                    ", ",
                )}.
            </p>
        </details>
    {/if}
    <Button disabled={disabled || !!issue} onclick={start}>
        {single ? "Use independent questions" : "Create answers"}
    </Button>
</section>
