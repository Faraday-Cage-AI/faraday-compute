<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { ApiError } from "#lib/api/errors.ts";
    import { useStudio } from "#lib/state/context.ts";
    import {
        caseDigest,
        comparison,
        openCases,
        prepareCases,
        verifyReceipt,
        verifyComparison,
        type ModelPair,
        type PairedReceipt,
        type Receipt,
        type Run,
    } from "./local-evaluation.ts";
    import Results from "./local-lora-results.svelte";
    import { focusLabel, type Checkpoint } from "./local-additions.ts";

    let {
        run,
        disabled,
        pending = $bindable(false),
        recent = $bindable(),
        pair,
        improve,
    }: {
        run: Run;
        disabled: boolean;
        pending?: boolean;
        recent?: Checkpoint;
        pair?: ModelPair;
        improve?: (label: string) => void;
    } = $props();
    const studio = useStudio();
    let source = $state<ReturnType<typeof openCases>>();
    let receipt = $state<Receipt>();
    let saved = $state<Receipt>();
    let both = $state(true);
    let paired = $state(false);
    let issue = $state("");
    let reading = $state(false);
    let picker: HTMLInputElement;
    let generation = 0;
    const prepared = $derived(
        source
            ? prepareCases(
                  source.file,
                  source.prompt,
                  source.answer,
                  run.labels,
              )
            : undefined,
    );
    let repeated = $state<Checkpoint>();
    const cases = $derived(repeated?.cases ?? prepared?.cases);
    const reusable = $derived(
        recent?.epoch === studio.epoch &&
            recent.receipt.dataset_id === run.dataset &&
            recent.receipt.run_id !== run.run
            ? recent
            : undefined,
    );
    const focus = $derived(
        receipt && recent && recent.receipt.run_id === run.run
            ? focusLabel(recent)
            : undefined,
    );
    const locked = $derived(disabled || reading || pending);
    const report = $derived(
        receipt && cases
            ? comparison(cases, run.labels, receipt, saved)
            : undefined,
    );

    onDestroy(() => {
        generation++;
        pending = false;
    });

    function clear() {
        generation++;
        source = undefined;
        recent = undefined;
        repeated = undefined;
        paired = false;
        both = true;
        saved = undefined;
        receipt = undefined;
        issue = "";
        reading = false;
    }

    async function load(input: HTMLInputElement, reference = false) {
        const file = input.files?.[0];
        if (!file || locked) return;
        input.value = "";
        if (reference) {
            saved = undefined;
            issue = "";
        } else clear();
        const version = ++generation;
        const epoch = studio.epoch;
        reading = true;
        try {
            if (file.size > 1048576) throw new Error("Use a file up to 1 MiB.");
            const raw = await file.text();
            if (version !== generation || epoch !== studio.epoch) return;
            if (reference) {
                if (!receipt || !cases) return;
                const parsed: Receipt = JSON.parse(raw);
                verifyReceipt(parsed, cases, receipt.cases_sha256, run, true);
                saved = parsed;
            } else source = openCases(raw, file.name);
        } catch (error) {
            if (version === generation && epoch === studio.epoch)
                issue = reference
                    ? "Choose scores from a different run on this dataset, with the same inputs and answers in the same order."
                    : error instanceof Error
                      ? error.message
                      : "Couldn’t read the file.";
        } finally {
            if (version === generation) reading = false;
        }
    }

    async function evaluate(prior?: Checkpoint) {
        const items = prior?.cases ?? cases;
        if (!items?.length || locked || !studio.connected || receipt) return;
        const target = run;
        // An already verified in-tab receipt costs no extra GPU pass.
        const ref = !prior && both ? pair : undefined;
        const epoch = studio.epoch;
        const version = ++generation;
        const current = () =>
            version === generation &&
            epoch === studio.epoch &&
            studio.connected &&
            run.run === target.run &&
            run.adapter === target.adapter &&
            run.dataset === target.dataset &&
            (!ref ||
                (ref.pin === pair?.pin &&
                    ref.earlier.run === pair.earlier.run &&
                    ref.earlier.adapter === pair.earlier.adapter));
        pending = true;
        issue = "";
        try {
            const hash = await caseDigest(items);
            if (!current() || disabled) return;
            if (prior) verifyReceipt(prior.receipt, items, hash, target, true);
            const data = await studio.api<Receipt | PairedReceipt>(
                "/v1/local-lora/datasets/" +
                    target.dataset +
                    "/" +
                    target.run +
                    "/evaluate",
                {
                    method: "POST",
                    timeoutMs: 75000,
                    body: JSON.stringify({
                        cases: items,
                        adapter_sha256: target.adapter,
                        ...(ref ? { compare_to: ref.pin } : {}),
                        approved: true,
                    }),
                },
            );
            if (!current()) return;
            if (ref) {
                if (!("latest" in data)) throw new Error();
                verifyComparison(data, items, hash, target, ref);
                saved = data.earlier;
                receipt = data.latest;
                paired = true;
            } else {
                if ("latest" in data) throw new Error();
                verifyReceipt(data, items, hash, target);
                if (prior) {
                    repeated = prior;
                    saved = prior.receipt;
                }
                receipt = data;
            }
            recent = { receipt, cases: items, epoch };
        } catch (error) {
            if (current())
                issue =
                    error instanceof ApiError && error.status === 409
                        ? error.message
                        : "Couldn’t verify the complete evaluation. Check the run before trying again.";
        } finally {
            if (version === generation) pending = false;
        }
    }
</script>

<section
    aria-label="Test a new file"
    class="grid min-w-0 grid-cols-1 gap-3 rounded-xl border p-3 text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
            <h4 class="font-medium">Test a new file</h4>
            <p class="text-xs text-muted-foreground">
                Up to 64 inputs with expected labels · CSV, TSV or JSON
            </p>
        </div>
        <input
            type="file"
            aria-label="Evaluation file"
            bind:this={picker}
            class="hidden"
            accept=".csv,.tsv,.json,.jsonl,.ndjson"
            disabled={locked}
            onchange={(e) => load(e.currentTarget)}
        />
        {#if source || repeated || reading || reusable}
            <Button
                size="sm"
                variant="ghost"
                disabled={pending || disabled}
                onclick={clear}
            >
                Clear file
            </Button>
        {/if}
        {#if !source && !reading && !repeated}
            <Button
                variant="outline"
                size="sm"
                disabled={locked}
                onclick={() => picker.click()}
            >
                Choose file
            </Button>
        {/if}
    </div>
    {#if reusable && !source && !reading && !repeated}
        {@const prior = reusable}
        <div
            class="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-muted/50 p-3"
        >
            <p class="text-xs text-muted-foreground">
                Previous run · {prior.receipt.scores.tuned_correct} of {prior
                    .cases.length} correct
            </p>
            <Button size="sm" disabled={locked} onclick={() => evaluate(prior)}>
                {pending
                    ? "Scoring both models…"
                    : "Score the same " +
                      prior.cases.length +
                      (prior.cases.length === 1 ? " case" : " cases")}
            </Button>
        </div>
    {/if}
    {#if source || repeated}
        {#if !receipt && source}
            <div class="grid grid-cols-2 gap-3">
                {#each ["prompt", "answer"] as key (key)}
                    <label class="grid min-w-0 gap-1 text-xs">
                        {key === "prompt" ? "Input column" : "Expected label"}
                        <select
                            disabled={locked}
                            class="w-full rounded-md border bg-background p-2"
                            value={key === "prompt"
                                ? source.prompt
                                : source.answer}
                            onchange={(e) => {
                                if (source) {
                                    if (key === "prompt")
                                        source.prompt = e.currentTarget.value;
                                    else source.answer = e.currentTarget.value;
                                    issue = "";
                                }
                            }}
                        >
                            <option value="">Choose column</option>
                            {#each source.file.columns as col (col)}<option
                                    value={col}
                                >
                                    {col}
                                </option>{/each}
                        </select>
                    </label>
                {/each}
            </div>
            {#if prepared?.warning}
                <p role="alert" class="text-xs text-destructive">
                    {prepared.warning}
                </p>
            {:else if cases}
                <ol
                    aria-label="Cases to score"
                    class="max-h-44 divide-y overflow-auto rounded-lg border px-3 text-xs"
                >
                    {#each cases as item, i (i)}
                        <li
                            class="grid grid-cols-[auto_1fr_auto] gap-2 py-2 wrap-anywhere"
                        >
                            <span class="text-muted-foreground">{i + 1}</span>
                            <span>{item.prompt}</span>
                            <code class="max-w-24">{item.expected}</code>
                        </li>
                    {/each}
                </ol>
                {#if pair}
                    <label class="flex items-center gap-2 text-xs font-medium">
                        <input
                            type="checkbox"
                            bind:checked={both}
                            disabled={locked}
                            class="accent-primary"
                        />
                        Compare the new model with the earlier one
                    </label>
                {/if}
                <p class="text-xs text-muted-foreground">
                    {#if pair && !both}New model only, against the base model.{/if}
                    Only inputs reach the model. This Mac discards the cases after
                    scoring.
                </p>
                <Button
                    size="sm"
                    class="justify-self-end"
                    disabled={locked}
                    onclick={() => evaluate()}
                >
                    {pending
                        ? "Scoring both models…"
                        : (pair && both ? "Compare on " : "Score ") +
                          cases.length +
                          (cases.length === 1 ? " case" : " cases")}
                </Button>
            {/if}
        {:else if report}
            <div class="flex flex-wrap items-center gap-2">
                <Button
                    size="sm"
                    variant="secondary"
                    onclick={() =>
                        studio.saveJson(receipt, "scores-" + run.run + ".json")}
                >
                    {paired ? "Save new scores" : "Save scores"}
                </Button>
                {#if paired && saved}
                    {@const prior = saved}
                    <Button
                        size="sm"
                        variant="outline"
                        onclick={() =>
                            studio.saveJson(
                                prior,
                                "scores-" + prior.run_id + ".json",
                            )}
                    >
                        Save earlier scores
                    </Button>
                {:else if saved}
                    <Button
                        size="sm"
                        variant="outline"
                        onclick={() => {
                            saved = undefined;
                            issue = "";
                        }}
                    >
                        Remove saved scores
                    </Button>
                {:else}
                    <label class="grid min-w-0 gap-1 text-xs">
                        Compare with saved scores
                        <input
                            type="file"
                            class="w-full min-w-0 text-xs file:mr-2 file:cursor-pointer file:rounded-lg file:bg-muted file:px-3 file:py-1"
                            disabled={locked}
                            accept=".json"
                            onchange={(e) => load(e.currentTarget, true)}
                        />
                    </label>
                {/if}
            </div>
            <p class="text-xs text-muted-foreground">
                {#if paired && saved && pair}
                    Earlier {saved.run_id.slice(0, 8)}{pair.active ===
                    saved.run_id
                        ? " (current)"
                        : ""}
                    · New {run.run.slice(0, 8)}{pair.active === run.run
                        ? " (current)"
                        : ""}
                    · Both downloads show the same total time.
                {:else if saved && repeated?.receipt.run_id === saved.run_id}Compared
                    with the last file scored in this view.
                {:else if saved}Saved run {saved.run_id.slice(0, 8)} · From your file.
                    Check its source.{:else}
                    Saved scores include predicted labels and timings. Request
                    text stays out of the download.
                {/if}
            </p>
        {/if}
        {#if report}
            {#if recent}
                <div
                    class="flex min-w-0 flex-wrap items-center justify-between gap-2 text-xs"
                >
                    <span class="text-muted-foreground">
                        Reuse these cases here until you clear the file or close
                        this view.
                    </span>
                    {#if improve && focus}
                        {@const label = focus[0]}
                        {@const name =
                            run.names?.find((row) => row.label === label)
                                ?.name ?? label}
                        <Button
                            disabled={locked}
                            size="sm"
                            variant="outline"
                            class="h-auto min-h-8 max-w-full py-1 wrap-anywhere whitespace-normal"
                            onclick={() => improve?.(label)}
                        >
                            Add examples for {name} · {focus[1]}
                            {focus[1] === 1 ? "miss" : "misses"}
                        </Button>
                    {/if}
                </div>
            {/if}
            {#key saved?.run_id}<Results
                    result={report}
                    {paired}
                    names={run.names}
                />{/key}
        {/if}
    {/if}
    {#if issue}<p role="alert" class="text-xs text-destructive">
            {issue}
        </p>{/if}
</section>
