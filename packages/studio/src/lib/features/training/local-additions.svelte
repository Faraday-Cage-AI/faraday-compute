<script lang="ts">
    import { onDestroy, tick } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        combine,
        overlap,
        readTrainingFile,
        type TrainingExample,
        type Checkpoint,
    } from "./local-additions.ts";
    import type { LabelName } from "./local-lora.ts";

    let {
        rows = $bindable([]),
        approved = $bindable(false),
        editing = $bindable(false),
        disabled,
        labels,
        names,
        limit,
        held,
        submit,
        canStart,
        issue = $bindable(""),
    }: {
        rows?: TrainingExample[];
        approved?: boolean;
        editing?: boolean;
        disabled: boolean;
        labels: string[];
        names?: LabelName[];
        limit: number;
        held?: Checkpoint;
        submit: () => void;
        canStart: boolean;
        issue: string;
    } = $props();

    const studio = useStudio();
    let panel: HTMLDetailsElement;
    let file: HTMLInputElement;
    let field = $state<HTMLTextAreaElement>();
    let name = $state("");
    let context = $state("");
    let requests = $state("");
    let warning = $state("");
    let loading = $state(false);
    let active = true;
    const locked = $derived(disabled || loading);
    const conflict = $derived(overlap(rows, held?.cases));
    const left = $derived(limit - rows.length);
    const pending = $derived(Boolean(requests.trim() || context.trim()));
    const display = (label: string) =>
        names?.find((x) => x.label === label)?.name;
    $effect(() => {
        editing = loading || pending;
    });
    onDestroy(() => {
        active = false;
        editing = false;
    });

    export async function suggest(code: string) {
        panel.open = true;
        if (!pending) name = code;
        await tick();
        field?.focus({ preventScroll: true });
        panel.scrollIntoView({ block: "center" });
    }
    export async function review() {
        panel.open = true;
        await tick();
        (panel.querySelector("ol") ?? panel).scrollIntoView({
            block: "center",
        });
    }
    function reset() {
        context = "";
        requests = "";
        warning = "";
    }
    function stage(incoming: TrainingExample[]) {
        const next = [...rows, ...incoming];
        if (next.length > limit)
            throw Error("This run has room for " + left + " more examples.");
        const error = overlap(next, held?.cases);
        if (error) throw Error(error);
        rows = next;
        approved = false;
        issue = "";
        reset();
    }
    function add() {
        try {
            stage(combine(context, requests, name, left, held?.cases));
        } catch (error) {
            warning =
                error instanceof Error ? error.message : "Check the examples.";
        }
    }
    async function load() {
        const picked = file.files?.[0];
        if (!picked || locked) return;
        file.value = "";
        warning = "";
        loading = true;
        const epoch = studio.epoch;
        try {
            if (picked.size > 1048576)
                throw Error("Select a file up to 1 MiB.");
            const raw = await picked.text();
            if (active && epoch === studio.epoch)
                stage(readTrainingFile(raw, picked.name, labels));
        } catch (error) {
            warning =
                error instanceof Error ? error.message : "Check the file.";
        } finally {
            if (active) loading = false;
        }
    }
    function remove(i?: number) {
        rows = rows.filter((_, index) => i !== undefined && index !== i);
        approved = false;
        issue = "";
        warning = "";
    }
</script>

<details
    bind:this={panel}
    class="min-w-0 rounded-xl border bg-background text-sm"
>
    <summary class="cursor-pointer px-3 py-2.5 font-medium select-none">
        Add training examples
        <span class="ml-1 text-xs font-normal text-muted-foreground">
            {rows.length ? rows.length + " selected" : "Optional"}
        </span>
    </summary>
    <div class="grid min-w-0 gap-3 px-3 pb-3">
        <p class="text-xs text-muted-foreground">
            Use new examples for this run. Keep evaluation cases separate. Your
            saved dataset stays unchanged.
        </p>
        <div class="flex flex-wrap items-center gap-2">
            <input
                type="file"
                aria-label="Extra training file"
                class="hidden"
                bind:this={file}
                accept=".csv,.tsv,.json,.jsonl,.ndjson"
                disabled={locked || left === 0}
                onchange={load}
            />
            <Button
                size="sm"
                variant="outline"
                disabled={locked || left === 0}
                onclick={() => file.click()}
            >
                Import examples
            </Button>
            <span class="text-xs text-muted-foreground">
                Use prompt and label columns · {left} available
            </span>
        </div>
        {#if left > 0}
            <fieldset
                disabled={locked}
                class="grid min-w-0 gap-2 border-t pt-3"
            >
                <label class="grid min-w-0 gap-1 text-xs font-medium">
                    Correct label
                    <select
                        bind:value={name}
                        class="min-w-0 rounded-md border bg-background p-2 text-sm"
                    >
                        <option value="">Choose a label</option>
                        {#each labels as code (code)}<option value={code}>
                                {code}{display(code)
                                    ? " · " + display(code)
                                    : ""}
                            </option>{/each}
                    </select>
                </label>
                <label class="grid min-w-0 gap-1 text-xs font-medium">
                    New requests · one per line
                    <textarea
                        bind:this={field}
                        bind:value={requests}
                        maxlength={25000}
                        class="w-full min-w-0 resize-y rounded-md border bg-background p-2 text-sm font-normal"
                        rows="2"
                        placeholder="Can we pick this up tomorrow?"></textarea>
                </label>
                <label class="grid min-w-0 gap-1 text-xs font-medium">
                    Optional context · one per line
                    <textarea
                        bind:value={context}
                        maxlength={25000}
                        class="w-full min-w-0 resize-y rounded-md border bg-background p-2 text-sm font-normal"
                        rows="2"
                        placeholder="The repair is complete."></textarea>
                </label>
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <p class="max-w-64 text-xs text-muted-foreground">
                        Each context goes before each request. Check that the
                        label still fits.
                    </p>
                    <div class="flex gap-1">
                        {#if pending}<Button
                                size="sm"
                                variant="ghost"
                                onclick={reset}
                            >
                                Clear draft
                            </Button>{/if}
                        <Button
                            size="sm"
                            variant="secondary"
                            disabled={locked || !requests.trim() || !name}
                            onclick={add}
                        >
                            Add to review
                        </Button>
                    </div>
                </div>
            </fieldset>
        {:else if pending}<Button size="sm" variant="ghost" onclick={reset}>
                Clear draft
            </Button>{/if}
        {#if warning || conflict}<p
                role="alert"
                class="text-xs text-destructive"
            >
                {warning || conflict}
            </p>{/if}
        {#if rows.length}
            <div class="flex items-center justify-between border-t pt-2">
                <span class="font-medium">
                    {rows.length} new {rows.length === 1
                        ? "example"
                        : "examples"}
                </span>
                <Button
                    variant="ghost"
                    size="sm"
                    disabled={locked}
                    onclick={() => remove()}
                >
                    Remove all
                </Button>
            </div>
            <ol
                aria-label="Examples to add"
                class="max-h-56 divide-y overflow-auto rounded-lg border px-2 text-xs"
            >
                {#each rows as row, i (row.prompt)}
                    <li
                        class="grid grid-cols-[1fr_auto_auto] items-center gap-1 py-1.5 wrap-anywhere"
                    >
                        <span>{row.prompt}</span>
                        <code class="max-w-20">{row.label}</code>
                        <Button
                            variant="ghost"
                            size="sm"
                            aria-label={"Remove example " + (i + 1)}
                            disabled={locked}
                            onclick={() => remove(i)}
                        >
                            Remove
                        </Button>
                    </li>
                {/each}
            </ol>
            <div class="flex flex-wrap items-center gap-2">
                <Button
                    size="sm"
                    variant="outline"
                    disabled={locked}
                    onclick={() =>
                        studio.saveJson(rows, "training-examples.json")}
                >
                    Save examples
                </Button>
                <span class="text-xs text-muted-foreground">
                    Includes text. Keep this file to repeat the run.
                </span>
            </div>
            <label class="flex items-start gap-2 text-xs">
                <input
                    type="checkbox"
                    class="mt-0.5 accent-primary"
                    disabled={locked || !!conflict || pending}
                    bind:checked={approved}
                />
                I reviewed these examples for training and kept all evaluation cases
                separate.
            </label>
            {#if pending}<p class="text-xs text-muted-foreground">
                    Add the draft or clear it to train.
                </p>{/if}
            {#if issue}<p role="alert" class="text-xs text-destructive">
                    {issue}
                </p>{/if}
            <div class="flex flex-wrap items-center justify-between gap-2">
                <p class="max-w-64 text-xs text-muted-foreground">
                    The new adapter will replace the current one on success.
                    Export the current one first if needed.
                </p>
                <Button
                    size="sm"
                    disabled={locked ||
                        !canStart ||
                        !approved ||
                        !!conflict ||
                        pending}
                    onclick={submit}
                >
                    Train with examples
                </Button>
            </div>
        {/if}
    </div>
</details>
