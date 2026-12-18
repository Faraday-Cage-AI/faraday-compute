<script lang="ts">
    import { validReview, type LabelName } from "./local-lora.ts";
    import { onDestroy } from "svelte";
    import { caseFold } from "unicode-case-folding";
    import { useStudio } from "#lib/state/context.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import { Button } from "#lib/components/ui/button/index.js";

    type Prediction = { label: string | null; ms: number };
    type Pair = { base: Prediction; tuned: Prediction };
    type Receipt = {
        review_qa?: number[];
        dataset_id: string;
        run_id: string;
        adapter_sha256: string;
        retained: false;
        provider_requests: 0;
        seconds: number;
    } & (Pair | { predictions: Pair[] });
    let {
        dataset,
        run,
        adapter,
        labelNames,
        active = false,
        disabled,
        pending = $bindable(false),
    }: {
        dataset: string;
        run: string;
        adapter: string;
        labelNames?: LabelName[];
        active?: boolean;
        disabled: boolean;
        pending?: boolean;
    } = $props();
    const studio = useStudio();
    const id = $props.id();
    let text = $state("");
    let multiple = $state(false);
    let issue = $state("");
    let result = $state<{ seconds: number; pairs: Pair[]; review: number[] }>();
    let alive = true;
    const inputs = $derived(
        (multiple ? text.split(/\r?\n/) : [text])
            .map((s) => s.trim())
            .filter(Boolean),
    );
    const warning = $derived.by(() => {
        if (inputs.length > 8) return "Use up to 8 inputs at once.";
        const encoder = new TextEncoder();
        const seen: string[] = [];
        for (const [i, value] of inputs.entries()) {
            const bytes = encoder.encode(value).length;
            if (bytes > 384)
                return (
                    "Shorten input " +
                    (i + 1) +
                    " by " +
                    (bytes - 384) +
                    " bytes."
                );
            const key = caseFold(value.replace(/\s+/g, " "));
            if (seen.includes(key))
                return "Remove the duplicate at input " + (i + 1) + ".";
            seen.push(key);
        }
        return "";
    });
    onDestroy(() => {
        alive = false;
        pending = false;
    });

    function reset() {
        result = undefined;
        issue = "";
    }

    async function predict() {
        if (
            warning ||
            !inputs.length ||
            disabled ||
            pending ||
            !studio.connected
        )
            return;
        const epoch = studio.epoch;
        const current = () =>
            alive && epoch === studio.epoch && studio.connected;
        const batch = inputs.length > 1;
        pending = true;
        reset();
        try {
            const response = await studio.api<Receipt>(
                "/v1/local-lora/datasets/" + dataset + "/" + run + "/predict",
                {
                    method: "POST",
                    timeoutMs: 75000,
                    body: JSON.stringify({
                        prompt: batch ? inputs : inputs[0],
                        approved: true,
                        adapter_sha256: adapter,
                    }),
                },
            );
            if (!current()) return;
            const pairs =
                "predictions" in response ? response.predictions : [response];
            if (
                response.dataset_id !== dataset ||
                response.run_id !== run ||
                response.adapter_sha256 !== adapter ||
                response.provider_requests !== 0 ||
                response.retained !== false ||
                !validReview(response.review_qa, inputs.length) ||
                !Number.isFinite(response.seconds) ||
                response.seconds < 0 ||
                "predictions" in response !== batch ||
                !Array.isArray(pairs) ||
                pairs.length !== inputs.length ||
                pairs.some((pair) =>
                    [pair.base, pair.tuned].some(
                        (r) =>
                            !Number.isFinite(r.ms) ||
                            r.ms < 0 ||
                            (r.label !== null && typeof r.label !== "string"),
                    ),
                )
            )
                throw new Error();
            result = {
                pairs,
                seconds: response.seconds,
                review: response.review_qa ?? [],
            };
        } catch (error) {
            if (current())
                issue =
                    error instanceof ApiError && error.status === 409
                        ? error.message
                        : "Couldn’t verify the predictions. Reopen the run and try again.";
        } finally {
            if (alive) pending = false;
        }
    }
</script>

<section
    class="grid min-w-0 gap-2 border-t pt-3 text-sm"
    aria-label="Try a new input"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <label for={id} class="font-medium">
            {multiple ? "Try several inputs" : "Try a new input"}{#if active}
                · Current model{/if}
        </label>
        <label
            class="flex cursor-pointer items-center gap-2 text-xs text-muted-foreground"
        >
            <input
                type="checkbox"
                class="accent-primary"
                bind:checked={multiple}
                onchange={reset}
                disabled={pending || disabled}
            />
            One per line
        </label>
    </div>
    <textarea
        {id}
        class="w-full rounded-lg border bg-background px-3 py-2"
        rows={multiple ? 4 : 2}
        bind:value={text}
        autocomplete="off"
        autocapitalize="off"
        spellcheck="false"
        aria-describedby={id + "-hint"}
        aria-invalid={!!warning}
        disabled={disabled || pending}
        oninput={reset}
        placeholder={multiple
            ? "Paste up to 8 examples, one per line. Leave out personal details."
            : "Enter a new example without personal details."}></textarea>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <span
            id={id + "-hint"}
            class="text-xs text-muted-foreground"
            class:text-destructive={!!warning}
        >
            {#if warning}{warning}{:else if multiple}One model load for up to 8
                inputs. Studio discards them.{:else}Runs once on this Mac.
                Studio discards the input.{/if}
        </span>
        <div class="ml-auto flex flex-wrap items-center justify-end gap-2">
            {#if text && !pending}
                <Button
                    size="sm"
                    variant="ghost"
                    onclick={() => {
                        text = "";
                        reset();
                    }}
                >
                    Clear
                </Button>
            {/if}
            <Button
                size="sm"
                disabled={disabled || pending || !inputs.length || !!warning}
                onclick={predict}
            >
                {pending
                    ? "Loading and comparing…"
                    : multiple && inputs.length > 1 && !warning
                      ? "Compare " + inputs.length + " inputs"
                      : "Compare predictions"}
            </Button>
        </div>
    </div>
    {#if issue}<p role="alert" class="text-sm text-destructive">{issue}</p>{/if}
    {#if result}
        <div role="status" class="grid min-w-0 gap-2">
            {#each result.pairs as pair, row (row)}
                {#if result.pairs.length > 1}
                    <div class="mt-1 flex items-baseline gap-2">
                        <span class="font-mono text-xs text-muted-foreground">
                            {row + 1}
                        </span>
                        <span class="min-w-0 wrap-anywhere">{inputs[row]}</span>
                        {#if pair.base.label !== pair.tuned.label}
                            <span
                                class="ml-auto text-xs font-medium text-primary"
                            >
                                Changed
                            </span>
                        {/if}
                    </div>
                {/if}
                {#if result.review.includes(row + 1)}
                    <p
                        class="rounded-lg border bg-muted px-3 py-2 text-sm font-medium"
                    >
                        Review this order. The model hasn’t seen this QA grade
                        in training.
                    </p>
                {/if}
                <div class="grid grid-cols-2 gap-2">
                    {#each [pair.base, pair.tuned] as guess, i (i)}
                        {@const name = labelNames?.find(
                            (pair) => pair.label === guess.label,
                        )?.name}
                        <div class="min-w-0 rounded-lg bg-muted/60 px-3 py-2">
                            <div
                                class="flex flex-wrap items-baseline justify-between gap-1 text-xs text-muted-foreground"
                            >
                                <span>{i ? "With LoRA" : "Base"}</span>
                                <span>{Math.round(guess.ms)} ms</span>
                            </div>
                            <p class="mt-1 font-mono wrap-anywhere">
                                {guess.label ?? "Invalid"}
                            </p>
                            {#if name}<p
                                    class="text-xs wrap-anywhere text-muted-foreground"
                                >
                                    {name}
                                </p>{/if}
                        </div>
                    {/each}
                </div>
            {/each}
            <p class="text-xs text-muted-foreground">
                {result.seconds.toFixed(1)}s including model loading.
                {#if result.pairs.length > 1}
                    {(result.seconds / result.pairs.length).toFixed(2)}s per
                    input on average. Label times include waiting in the batch.
                {/if}
                Scores are unchanged.
            </p>
        </div>
    {/if}
</section>
