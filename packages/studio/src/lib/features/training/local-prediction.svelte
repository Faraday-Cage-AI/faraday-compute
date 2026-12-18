<script lang="ts">
    import { onDestroy } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import { Button } from "#lib/components/ui/button/index.js";

    type Prediction = { label: string | null; ms: number };
    type Receipt = {
        dataset_id: string;
        run_id: string;
        adapter_sha256: string;
        retained: false;
        provider_requests: 0;
        base: Prediction;
        tuned: Prediction;
        seconds: number;
    };
    let {
        dataset,
        run,
        adapter,
        disabled,
        pending = $bindable(false),
    }: {
        dataset: string;
        run: string;
        adapter: string;
        disabled: boolean;
        pending?: boolean;
    } = $props();
    const studio = useStudio();
    let text = $state("");
    let issue = $state("");
    let result = $state<Receipt>();
    let alive = true;
    const bytes = $derived(new TextEncoder().encode(text.trim()).length);
    onDestroy(() => {
        alive = false;
        pending = false;
    });

    async function predict() {
        if (!bytes || bytes > 384 || disabled || pending || !studio.connected)
            return;
        const epoch = studio.epoch;
        const current = () =>
            alive && epoch === studio.epoch && studio.connected;
        pending = true;
        issue = "";
        result = undefined;
        try {
            const response = await studio.api<Receipt>(
                "/v1/local-lora/datasets/" + dataset + "/" + run + "/predict",
                {
                    method: "POST",
                    timeoutMs: 75000,
                    body: JSON.stringify({
                        prompt: text.trim(),
                        approved: true,
                        adapter_sha256: adapter,
                    }),
                },
            );
            if (!current()) return;
            if (
                response.dataset_id !== dataset ||
                response.run_id !== run ||
                response.adapter_sha256 !== adapter ||
                response.provider_requests !== 0 ||
                response.retained !== false ||
                !Number.isFinite(response.seconds) ||
                [response.base, response.tuned].some(
                    (r) =>
                        !Number.isFinite(r.ms) ||
                        r.ms < 0 ||
                        (r.label !== null && typeof r.label !== "string"),
                )
            )
                throw new Error();
            result = response;
        } catch (error) {
            if (current())
                issue =
                    error instanceof ApiError && error.status === 409
                        ? error.message
                        : "Couldn’t verify this prediction. Reopen the run and try again.";
        } finally {
            if (alive) pending = false;
        }
    }
</script>

<section class="grid gap-2 border-t pt-3 text-sm" aria-label="Try a new input">
    <label class="grid gap-2 font-medium">
        Try a new input
        <textarea
            class="w-full rounded-lg border bg-background px-3 py-2 font-normal"
            rows={2}
            maxlength={384}
            bind:value={text}
            autocomplete="off"
            autocapitalize="off"
            spellcheck="false"
            disabled={disabled || pending}
            oninput={() => {
                result = undefined;
                issue = "";
            }}
            placeholder="Enter a new example without personal details."
        ></textarea>
    </label>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <span class="text-xs text-muted-foreground">
            {#if bytes > 384}Shorten by {bytes - 384} bytes.{:else}Runs once on
                this Mac. Studio discards the input.{/if}
        </span>
        <Button
            size="sm"
            disabled={disabled || pending || !bytes || bytes > 384}
            onclick={predict}
        >
            {pending ? "Loading and comparing…" : "Compare predictions"}
        </Button>
    </div>
    {#if issue}<p role="alert" class="text-sm text-destructive">{issue}</p>{/if}
    {#if result}
        <div role="status" class="grid gap-2">
            <div class="grid grid-cols-2 gap-2">
                {#each [result.base, result.tuned] as guess, i (i)}
                    <div class="rounded-lg bg-muted/60 px-3 py-2">
                        <div
                            class="flex flex-wrap items-baseline justify-between gap-1 text-xs text-muted-foreground"
                        >
                            <span>{i ? "With LoRA" : "Base"}</span>
                            <span>{Math.round(guess.ms)} ms</span>
                        </div>
                        <p class="mt-1 font-mono wrap-anywhere">
                            {guess.label ?? "Invalid"}
                        </p>
                    </div>
                {/each}
            </div>
            <p class="text-xs text-muted-foreground">
                {result.seconds.toFixed(1)}s including model loading. This input
                does not affect the scores.
            </p>
        </div>
    {/if}
</section>
