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
    import type { Addition } from "./trial-revision.ts";
    let {
        additions,
        capacity,
        locked,
        onadd,
        result,
        initial,
        baseline,
        disabled,
    }: {
        result: Trial;
        initial: string;
        additions: Addition[];
        capacity: number;
        locked: boolean;
        onadd: (row: Addition) => void;
        baseline: string;
        disabled: boolean;
    } = $props();
    const studio = useStudio();
    const rule = $derived(result.rule);
    const labels = $derived(rule ? [rule.below, rule.above] : result.labels);
    let answer = $state("");
    let group = $state("");
    let teaching = $state(false);
    const synthetic = $derived(result.evidence_kind === "synthetic");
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
    const duplicate = $derived(
        additions.some(
            (r) =>
                r.prompt === input ||
                (!!group.trim() && r.group === group.trim()),
        ),
    );
    const ready = $derived(
        !disabled &&
            !pending &&
            !locked &&
            !initial &&
            !!prediction &&
            !!input &&
            !!answer.trim() &&
            additions.length < capacity &&
            !duplicate &&
            (synthetic || !!group.trim()),
    );
    function stage() {
        if (!ready) return;
        onadd({
            prompt: input,
            answer: answer.trim(),
            ...(synthetic ? {} : { group: group.trim() }),
        });
        left = right = text = "";
        reset();
    }
    let active = true;
    onDestroy(() => (active = false));
    onMount(() => {
        if (initial) editor?.focus();
    });
    function reset() {
        prediction = undefined;
        answer = group = "";
        teaching = false;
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
            Predictions are temporary and don’t change your scores.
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
        {#if initial}
            <p class="text-xs text-muted-foreground">
                Edits to development cases stay out of training. Reopen Try an
                input for a new example.
            </p>
        {:else if !locked && (labels || result.mode === "records")}
            {#if additions.length >= capacity}
                <p class="text-xs text-muted-foreground">
                    Training limit reached for this version.
                </p>
            {:else if teaching}
                <fieldset
                    disabled={disabled || pending}
                    class="grid min-w-0 gap-3"
                >
                    <label class="grid min-w-0 gap-1.5 text-xs font-medium">
                        Correct answer
                        {#if labels}
                            <select
                                bind:value={answer}
                                class="h-9 w-full min-w-0 rounded-md border bg-background px-2 text-sm"
                            >
                                <option value="" disabled>
                                    Choose a label
                                </option>
                                {#each labels as label (label)}<option
                                        value={label}
                                    >
                                        {label}
                                    </option>{/each}
                            </select>
                        {:else}
                            <textarea
                                maxlength="1000"
                                bind:value={answer}
                                class="min-h-20 w-full rounded-md border bg-background p-2 font-mono text-xs"
                                placeholder="Expected JSON record"></textarea>
                        {/if}
                    </label>
                    {#if !synthetic}
                        <label class="grid gap-1.5 text-xs font-medium">
                            Group ID
                            <input
                                bind:value={group}
                                maxlength="1000"
                                class="h-9 min-w-0 rounded-md border bg-background px-2 text-sm"
                                placeholder="Same format as your upload"
                            />
                            <span class="font-normal text-muted-foreground">
                                Use a new case from an independent group. Only a
                                hash of the ID leaves this tab.
                            </span>
                        </label>
                    {/if}
                    {#if duplicate}<p class="text-xs text-warning">
                            This input or group is already in review.
                        </p>{/if}
                    <div class="flex flex-wrap gap-2">
                        <Button size="sm" disabled={!ready} onclick={stage}>
                            Add for review
                        </Button>
                        <Button
                            size="sm"
                            variant="ghost"
                            onclick={() => (teaching = false)}
                        >
                            Cancel
                        </Button>
                    </div>
                </fieldset>
            {:else}
                <Button
                    class="justify-self-start"
                    size="sm"
                    variant="outline"
                    {disabled}
                    onclick={() => (teaching = true)}
                >
                    Teach this example
                </Button>
            {/if}
        {/if}
    {/if}
</section>
