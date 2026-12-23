<script lang="ts">
    import { untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import ContextPreview from "./context-preview.svelte";
    import {
        independent,
        privateHeader,
        suggest,
        type ParsedUpload,
        type Mapping,
    } from "./upload.ts";
    import {
        requestField,
        replyColumns,
        replyField,
        mapReplyPairs,
        type Labels,
        type PairFields,
    } from "./upload-labels.ts";

    let {
        source,
        mapping,
        previous,
        disabled,
        choose,
        back,
    }: {
        source: ParsedUpload;
        mapping: Mapping;
        disabled: boolean;
        previous: PairFields | undefined;
        choose: (labels: Labels, fields: PairFields) => void;
        back: () => void;
    } = $props();

    const titles = {
        prompt: "Request column",
        group: "Group by",
        first: "First reply column",
        second: "Second reply column",
        context: "Supporting facts",
    };
    const fields = $state<PairFields>(
        untrack(
            () =>
                previous ?? {
                    prompt: requestField(mapping.prompt) ? mapping.prompt : "",
                    group: mapping.group,
                    ...replyColumns(source.columns),
                    context: "",
                },
        ),
    );
    const outcome = $derived(mapReplyPairs(source, fields));
    const labels = $derived(typeof outcome === "string" ? null : outcome);
    const counts = $derived.by(() => {
        if (!labels) return "";
        const pairs = labels.rows.filter((r) => r.replies).length;
        const unanswered = labels.rows.length - pairs;
        return (
            pairs +
            (pairs === 1 ? " pair" : " pairs") +
            (unanswered ? " · " + unanswered + " unanswered" : "")
        );
    });
    function allowed(role: keyof PairFields, column: string) {
        if (role === "first" || role === "second") return replyField(column);
        if (role === "group")
            return (
                !privateHeader(column) &&
                column.trim().toLowerCase() !== "context" &&
                (!!suggest([column]).group || requestField(column))
            );
        return requestField(column);
    }
</script>

<section
    aria-label="Map reply pairs"
    class="mx-auto mt-5 max-w-3xl space-y-4 rounded-xl border p-4 text-sm sm:p-6"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="font-semibold">Review two replies</h3>
        <Button size="sm" variant="ghost" {disabled} onclick={back}>
            Back to columns
        </Button>
    </div>
    <p class="text-muted-foreground">
        Choose two drafts for each request. Studio shuffles them before you
        pick. Include facts only if they apply to both drafts.
    </p>
    <fieldset {disabled} class="grid min-w-0 gap-3 sm:grid-cols-2">
        <legend class="sr-only">Reply columns</legend>
        {#each Object.keys(titles) as key (key)}
            {@const role = key as keyof PairFields}
            <label class="min-w-0 font-medium">
                {titles[role]}{#if role === "context"}<span
                        class="ml-1 font-normal text-muted-foreground"
                    >
                        · Optional
                    </span>{/if}
                <select
                    class="mt-1 block h-10 w-full min-w-0 truncate rounded-lg border bg-background px-2 text-sm font-normal focus-visible:ring-2 focus-visible:ring-ring sm:h-9"
                    bind:value={fields[role]}
                >
                    <option value="">
                        {role === "context" ? "None" : "Select column"}
                    </option>
                    {#if role === "group"}<option value={independent}>
                            Each question is independent
                        </option>{/if}
                    {#each source.columns as column (column)}
                        {#if allowed(role, column)}<option
                                value={column}
                                disabled={fields[role] !== column &&
                                    Object.values(fields).includes(column)}
                            >
                                {column}
                            </option>{/if}
                    {/each}
                </select>
            </label>
        {/each}
    </fieldset>
    {#if typeof outcome === "string"}
        <p role="status" class="text-muted-foreground">{outcome}</p>
    {:else}
        {#if outcome.rows.length}
            <div class="space-y-2">
                <p class="text-xs text-muted-foreground">
                    {counts} · Preview the model input
                </p>
                {#key outcome.rows}<ContextPreview rows={outcome.rows} />{/key}
            </div>
        {:else}<p role="status">
                No usable pairs. Choose two different replies with text in both
                columns.
            </p>{/if}
        {#if outcome.omitted.length}
            <details
                class="text-xs [overflow-wrap:anywhere] text-muted-foreground"
            >
                <summary class="cursor-pointer">
                    {outcome.omitted.length} excluded · Check rows
                </summary>
                <p class="mt-1">
                    Check for missing or private details, duplicates,
                    conflicting records and identical replies on rows {outcome.omitted.join(
                        ", ",
                    )}.
                </p>
            </details>
        {/if}
    {/if}
    <Button
        disabled={disabled || !labels?.rows.length}
        onclick={() => {
            if (!disabled && labels?.rows.length) choose(labels, { ...fields });
        }}
    >
        Start review
    </Button>
</section>
