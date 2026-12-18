<script lang="ts">
    import { onDestroy } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { short } from "#lib/format/index.ts";

    interface Checkpoint {
        run_id: string;
        artifact_sha256: string;
        source_id: string;
        trial: number;
        metric: "exact_match" | "json_match" | "replay";
        evidence_kind: "synthetic" | "customer";
    }
    interface Step {
        name: string;
        description: string;
        args: string;
        result: string;
        json: boolean;
    }
    type Example = {
        prompt: string;
        calls: {
            name: string;
            description: string;
            arguments: Record<string, unknown>;
            result: unknown;
        }[];
    };
    interface Preview {
        plan: {
            review_id: string;
            checkpoint: Checkpoint;
            calls_per_input: number[];
            max_completion_length: number;
            timeout_seconds: number;
        };
        prediction_id: string;
    }
    const errors = {
        incomplete: "The model stopped before finishing.",
        unrecorded_action: "The model requested a different tool or arguments.",
        invalid_output: "The answer was invalid or withheld.",
    };
    interface Receipt {
        prediction_id: string;
        retained: false;
        provider_requests: 0;
        seconds: number;
        predictions: {
            output: string | null;
            status: "answered" | keyof typeof errors;
            input_tokens: number;
            output_tokens: number;
            replayed_calls: number;
            ms: number;
        }[];
    }
    let {
        checkpoint,
        pending = $bindable(false),
    }: {
        checkpoint: Checkpoint;
        pending?: boolean;
    } = $props();
    const studio = useStudio();
    const epoch = studio.epoch;
    const id = $props.id();
    const path = $derived("/v1/improvements/" + checkpoint.run_id + "/predict");
    const workflow = $derived(checkpoint.metric === "replay");
    let active = true;
    let prompt = $state("");
    let batch = $state(false);
    let calls = $state<Step[]>([]);
    let preview = $state<{ review: Preview; examples: Example[] }>();
    let receipt = $state<Receipt>();
    const current = () => active && studio.connected && studio.epoch === epoch;
    const inputs = $derived(
        (batch ? prompt.split(/\r?\n/) : [prompt])
            .map((s) => s.trim())
            .filter(Boolean),
    );
    const issue = $derived(
        inputs.length > 8
            ? "Use up to eight inputs at once."
            : inputs.some((s) => s.length > 4000)
              ? "Limit each input to 4,000 characters."
              : "",
    );
    const field =
        "w-full min-w-0 rounded-md border bg-background px-2.5 py-2 text-sm disabled:bg-muted/50";
    const frozen = $derived(pending || !!preview);
    onDestroy(() => {
        active = false;
        pending = false;
    });

    function steps() {
        return calls.map((c, index) => {
            if (!c.name.trim() || !c.description.trim() || !c.result.trim())
                throw new Error("Complete recorded step " + (index + 1) + ".");
            try {
                const args = JSON.parse(c.args || "{}");
                if (!args || typeof args !== "object" || Array.isArray(args))
                    throw new Error();
                return {
                    name: c.name.trim(),
                    description: c.description.trim(),
                    arguments: args,
                    result: c.json ? JSON.parse(c.result) : c.result,
                };
            } catch {
                throw new Error(
                    "Check the arguments and result for step " +
                        (index + 1) +
                        ".",
                );
            }
        });
    }

    async function review() {
        if (!current() || pending || preview || issue || !inputs.length) return;
        const examples = inputs.map((value) => ({
            prompt: value,
            calls: steps(),
        }));
        receipt = undefined;
        pending = true;
        try {
            const info = await studio.post<Preview>(path + "/preview", {
                examples,
                evidence_kind: checkpoint.evidence_kind,
            });
            if (!current()) return;
            const source = info.plan.checkpoint;
            if (
                source.run_id !== checkpoint.run_id ||
                source.source_id !== checkpoint.source_id ||
                source.artifact_sha256 !== checkpoint.artifact_sha256 ||
                source.trial !== checkpoint.trial ||
                source.metric !== checkpoint.metric ||
                source.evidence_kind !== checkpoint.evidence_kind ||
                !info.plan.review_id ||
                !/^[a-f0-9]{64}$/.test(info.prediction_id) ||
                info.plan.calls_per_input.length !== examples.length ||
                !examples.every(
                    (item, i) =>
                        item.calls.length === info.plan.calls_per_input[i],
                )
            )
                throw new Error(
                    "The checkpoint or inputs changed. Reopen the draft.",
                );
            preview = { review: info, examples };
        } finally {
            if (current()) pending = false;
        }
    }
    async function predict() {
        if (!current() || pending || !preview) return;
        const { review, examples } = preview;
        pending = true;
        try {
            const result = await studio.api<Receipt>(path, {
                method: "POST",
                timeoutMs: 90000,
                body: JSON.stringify({
                    examples,
                    evidence_kind: checkpoint.evidence_kind,
                    approved: true,
                    review_id: review.plan.review_id,
                    approved_prediction_id: review.prediction_id,
                }),
            });
            if (!current()) return;
            if (
                result.prediction_id !== review.prediction_id ||
                result.provider_requests !== 0 ||
                result.retained !== false ||
                result.predictions.length !== examples.length ||
                !result.predictions.every((row, i) =>
                    row.status === "answered"
                        ? typeof row.output === "string" &&
                          row.replayed_calls === examples[i].calls.length
                        : Object.hasOwn(errors, row.status) &&
                          row.output === null,
                )
            )
                throw new Error(
                    "Incomplete prediction receipt. Check this run before trying again.",
                );
            receipt = result;
        } finally {
            if (current()) {
                preview = undefined;
                pending = false;
            }
        }
    }
    function clear() {
        receipt = undefined;
        preview = undefined;
        prompt = "";
        calls = [];
        batch = false;
    }
</script>

<section class="grid min-w-0 gap-2 border-t pt-3" aria-label="Try checkpoint">
    <div class="flex flex-wrap items-center justify-between gap-2">
        <label for={id} class="text-sm font-medium">Try checkpoint</label>
        {#if !workflow}
            <label class="flex items-center gap-2 text-muted-foreground">
                <input
                    type="checkbox"
                    class="accent-primary"
                    bind:checked={batch}
                    disabled={frozen}
                    onchange={() => (receipt = undefined)}
                />One per line
            </label>
        {/if}
    </div>
    <textarea
        {id}
        class={field}
        rows={batch ? 4 : 2}
        bind:value={prompt}
        disabled={frozen}
        autocomplete="off"
        spellcheck="false"
        aria-invalid={!!issue}
        oninput={() => (receipt = undefined)}
        placeholder={batch
            ? "Up to eight new inputs"
            : workflow
              ? "Enter a new task"
              : "Enter a new input"}></textarea>
    {#if workflow}
        {#each calls as step, i (step)}
            <fieldset
                class="grid min-w-0 gap-2 rounded-md border p-2"
                disabled={frozen}
            >
                <legend class="px-1 font-medium">Recorded step {i + 1}</legend>
                <label>
                    Tool name<input
                        class={field}
                        bind:value={step.name}
                        placeholder="stock"
                        oninput={() => (receipt = undefined)}
                        autocomplete="off"
                    />
                </label>
                <label>
                    Description<input
                        class={field}
                        bind:value={step.description}
                        placeholder="Read status"
                        oninput={() => (receipt = undefined)}
                        autocomplete="off"
                    />
                </label>
                <label>
                    Arguments (JSON)<input
                        class={field}
                        bind:value={step.args}
                        placeholder={"{}"}
                        oninput={() => (receipt = undefined)}
                        autocomplete="off"
                    />
                </label>
                <label>
                    Recorded result<textarea
                        rows="2"
                        class={field}
                        bind:value={step.result}
                        placeholder="low"
                        oninput={() => (receipt = undefined)}
                        autocomplete="off"
                        spellcheck="false"></textarea>
                </label>
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <label class="flex items-center gap-2">
                        <input
                            type="checkbox"
                            bind:checked={step.json}
                            onchange={() => (receipt = undefined)}
                        />Result is JSON
                    </label>
                    <Button
                        size="sm"
                        variant="ghost"
                        onclick={() => {
                            calls.splice(i, 1);
                            receipt = undefined;
                        }}
                    >
                        Remove step
                    </Button>
                </div>
            </fieldset>
        {/each}
        <div class="flex flex-wrap items-center gap-2">
            {#if !frozen && calls.length < 8}
                <Button
                    size="sm"
                    variant="outline"
                    onclick={() => {
                        calls.push({
                            name: "",
                            description: "",
                            args: "{}",
                            result: "",
                            json: false,
                        });
                        receipt = undefined;
                    }}
                >
                    Add recorded result
                </Button>
            {/if}
            <span class="text-muted-foreground">
                Only recorded steps can run. No live tools.
            </span>
        </div>
    {/if}
    {#if issue}<p role="alert">{issue}</p>{/if}
    {#if pending}
        <p role="status">
            {preview
                ? "Loading the checkpoint and predicting…"
                : "Checking the inputs…"}
        </p>
    {:else if preview}
        <p>
            Trial {checkpoint.trial} · {short(checkpoint.artifact_sha256)} · {inputs.length}
            {inputs.length === 1 ? "input" : "inputs"} · Up to {preview.review
                .plan.max_completion_length} output tokens per {workflow
                ? "action"
                : "input"} · {preview.review.plan.timeout_seconds}s limit
        </p>
        <p class="text-muted-foreground">
            Runs once on this worker. Inputs and answers aren’t saved. Nothing
            deploys.
        </p>
        <div class="flex flex-wrap gap-2">
            <ActionButton size="sm" action={predict}>
                Run prediction
            </ActionButton>
            <Button
                size="sm"
                variant="outline"
                onclick={() => (preview = undefined)}
            >
                Edit inputs
            </Button>
        </div>
    {:else}
        {#if receipt}
            <div class="grid gap-2" role="status">
                {#each receipt.predictions as row, i (i)}
                    <div class="min-w-0 rounded-md bg-muted px-3 py-2">
                        {#if receipt.predictions.length > 1}<span
                                class="text-muted-foreground"
                            >
                                Input {i + 1}
                            </span>{/if}
                        <p
                            class="text-sm font-medium break-words whitespace-pre-wrap"
                            dir="auto"
                        >
                            {row.status === "answered"
                                ? row.output
                                : errors[row.status]}
                        </p>
                        <p class="mt-1 text-muted-foreground">
                            {row.ms.toFixed(1)} ms · {row.input_tokens} tokens in
                            · {row.output_tokens} out{#if workflow}
                                · {row.replayed_calls} recorded {row.replayed_calls ===
                                1
                                    ? "step"
                                    : "steps"}{/if}
                        </p>
                    </div>
                {/each}
                <p class="text-muted-foreground">
                    {receipt.seconds.toFixed(2)} s total including model load. Answers
                    are ungraded.
                </p>
            </div>
        {:else}
            <p class="text-muted-foreground">
                {checkpoint.evidence_kind === "synthetic"
                    ? "Synthetic examples only."
                    : "Use approved data only."} Leave out personal details and credentials.
            </p>
        {/if}
        <div class="flex flex-wrap gap-2">
            <ActionButton
                size="sm"
                action={review}
                disabled={!!issue || inputs.length === 0}
            >
                Review prediction
            </ActionButton>
            {#if prompt || calls.length}<Button
                    size="sm"
                    variant="ghost"
                    onclick={clear}
                >
                    Clear
                </Button>{/if}
        </div>
    {/if}
</section>
