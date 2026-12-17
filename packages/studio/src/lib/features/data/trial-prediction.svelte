<script lang="ts">
    import { onDestroy, onMount, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        methods,
        verifyPrediction,
        type Trial,
        type Prediction,
        type ProbeResult,
    } from "./cpu-trial.ts";
    let {
        result,
        initial,
        baseline,
        disabled,
    }: { result: Trial; initial: string; baseline: string; disabled: boolean } =
        $props();
    const studio = useStudio();
    const rule = $derived(result.rule);
    let text = $state(untrack(() => initial));
    let fields = $state(untrack(() => !initial && !!result.rule));
    let left = $state("");
    let right = $state("");
    let pending = $state(false);
    let error = $state(false);
    let prediction = $state.raw<Prediction>();
    let editor = $state<HTMLTextAreaElement>();
    const valid = (s: string) => /^(?:0|[1-9][0-9]{0,8})$/.test(s);
    const input = $derived(
        fields && rule
            ? valid(left) && valid(right)
                ? JSON.stringify({ [rule.left]: left, [rule.right]: right })
                : ""
            : text.trim(),
    );
    let active = true;
    onDestroy(() => (active = false));
    onMount(() => {
        if (initial) editor?.focus();
    });
    function reset() {
        prediction = undefined;
        error = false;
    }
    async function predict() {
        if (disabled || pending || !input || !studio.connected) return;
        const epoch = studio.epoch,
            source = result,
            value = input;
        const current = () =>
            active &&
            epoch === studio.epoch &&
            source === result &&
            value === input &&
            studio.connected;
        pending = true;
        reset();
        try {
            const response = await studio.post<ProbeResult>(
                "/v1/data/datasets/" + source.dataset_id + "/cpu-trial",
                {
                    mode: source.mode,
                    expected_dev_sha256: source.dev_sha256,
                    approved: true,
                    probe: value,
                },
            );
            if (current()) prediction = verifyPrediction(response, source);
        } catch {
            if (current()) error = true;
        } finally {
            pending = false;
        }
    }
</script>

<section class="grid min-w-0 gap-3 border-t p-4" aria-label="Try an input">
    {#if rule}
        <div class="flex flex-wrap items-center justify-between gap-2">
            <h4 class="font-medium">Try another decision</h4>
            <Button
                size="sm"
                variant="link"
                class="h-auto p-0"
                disabled={disabled || pending}
                onclick={() => {
                    fields = !fields;
                    reset();
                }}
            >
                {fields ? "Paste input" : "Enter quantities"}
            </Button>
        </div>
    {/if}
    {#if rule && fields}
        <fieldset
            disabled={disabled || pending}
            class="grid min-w-0 gap-3 @xs:grid-cols-2"
        >
            <label class="min-w-0 text-xs wrap-anywhere">
                {rule.left}
                <input
                    inputmode="numeric"
                    maxlength="9"
                    class="mt-1 block h-9 w-full min-w-0 rounded-md border bg-background px-3 text-sm"
                    placeholder="Quantity"
                    bind:value={left}
                    oninput={reset}
                />
            </label>
            <label class="min-w-0 text-xs wrap-anywhere">
                {rule.right}
                <input
                    inputmode="numeric"
                    maxlength="9"
                    class="mt-1 block h-9 w-full min-w-0 rounded-md border bg-background px-3 text-sm"
                    placeholder="Quantity"
                    bind:value={right}
                    oninput={reset}
                />
            </label>
        </fieldset>
        {#if (left && !valid(left)) || (right && !valid(right))}<p
                class="text-xs text-destructive"
            >
                Use whole numbers from 0 to 999,999,999 with no leading zeros.
            </p>{/if}
    {:else}
        <label class="font-medium">
            New input
            <textarea
                class="mt-2 block min-h-24 w-full rounded-md border bg-background p-2 font-mono text-xs font-normal"
                maxlength="4000"
                bind:this={editor}
                bind:value={text}
                disabled={disabled || pending}
                placeholder="Paste an example or edit a development case"
                oninput={reset}></textarea>
        </label>
    {/if}
    <div class="flex flex-wrap items-center gap-3">
        <p
            class="min-w-0 grow basis-52 text-xs leading-relaxed text-muted-foreground"
        >
            {result.evidence_kind === "synthetic"
                ? "Use synthetic examples only."
                : "Use approved inputs only."}
            The workspace rebuilds the models on demand. This input stays out of training
            and scores.
        </p>
        <Button
            size="sm"
            onclick={predict}
            disabled={disabled || pending || !input}
        >
            {pending ? "Running…" : "Run prediction"}
        </Button>
    </div>
    {#if error}<p role="alert" class="text-xs text-destructive">
            Couldn’t run that input. Check the format and remove any private
            details.
        </p>{/if}
    {#if prediction}
        <div class="grid min-w-0 gap-2 @md:grid-cols-2" role="status">
            {#each [baseline, methods[result.method]] as label, i (label)}
                <div class="min-w-0 rounded-md bg-muted/60 p-3">
                    <div class="mb-1 text-xs text-muted-foreground">
                        {label}
                    </div>
                    <code
                        class="block text-xs wrap-anywhere whitespace-pre-wrap"
                    >
                        {(i === 0
                            ? prediction.baseline
                            : prediction.candidate) ?? "No answer"}
                    </code>
                </div>
            {/each}
        </div>
    {/if}
</section>
