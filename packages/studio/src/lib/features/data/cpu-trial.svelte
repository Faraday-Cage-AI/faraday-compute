<script lang="ts">
    import { onDestroy, tick, untrack } from "svelte";
    import CpuIcon from "@lucide/svelte/icons/cpu";
    import LoaderIcon from "@lucide/svelte/icons/loader-circle";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import type { EvalCheck } from "./eval-check.ts";
    import {
        canTry,
        methods,
        time,
        verifyTrial,
        type Trial,
    } from "./cpu-trial.ts";
    import TrialCases from "./trial-cases.svelte";
    import TrialPrediction from "./trial-prediction.svelte";

    import { readChecks, appendCorrections } from "./trial-checks.ts";
    import TrialRevision from "./trial-revision.svelte";
    import type { Addition } from "./trial-revision.ts";
    import type { DataArtifact } from "./types.ts";
    let {
        report,
        onadopt,
        disabled = false,
    }: {
        report: EvalCheck;
        disabled?: boolean;
        onadopt?: (dataset: DataArtifact) => Promise<void>;
    } = $props();
    const studio = useStudio();
    const epoch = untrack(() => studio.epoch);
    const allowed = $derived(
        epoch === studio.epoch &&
            studio.connected &&
            studio.workspace?.workspace_role !== "viewer" &&
            canTry(report),
    );
    let result = $state.raw<Trial>();
    let additions = $state.raw<Addition[]>([]);
    let locked = $state(false);
    let picker = $state<HTMLInputElement>();
    let review = $state<HTMLElement>();
    let loadingFile = $state(false);
    let fileError = $state("");
    const capacity = $derived(
        Math.min(
            64,
            1000 - report.counts.train - report.counts.dev - report.counts.test,
        ),
    );
    let pending = $state(false);
    let error = $state("");
    let tab = $state<"inspect" | "predict" | null>(null);
    let input = $state("");
    let title = $state<HTMLElement>();
    let active = true;
    onDestroy(() => {
        active = false;
    });
    function toggle(next: "inspect" | "predict") {
        input = "";
        tab = tab === next ? null : next;
    }
    function edit(text: string) {
        input = text;
        tab = "predict";
    }
    async function addFile(file: File) {
        if (pending || loadingFile || disabled || locked || !allowed || !result)
            return;
        const source = result,
            batch = additions;
        const here = () =>
            active &&
            allowed &&
            result === source &&
            report.dataset_id === source.dataset_id &&
            additions === batch &&
            !locked &&
            !disabled;
        loadingFile = true;
        fileError = "";
        try {
            if (file.size > 1048576) throw new Error("Use a file up to 1 MiB.");
            const text = await file.text();
            if (!here()) return;
            const rows = readChecks(
                text,
                file.name,
                source.evidence_kind === "synthetic",
            );
            const labels = source.rule
                ? [source.rule.above, source.rule.below]
                : source.labels;
            additions = appendCorrections(batch, rows, capacity, labels);
            await tick();
            if (active && allowed && result === source) {
                review?.focus({ preventScroll: true });
                review?.scrollIntoView({ block: "nearest" });
            }
        } catch (err) {
            if (here()) {
                // Approval is tied to the exact array under review. Keep the
                // rows, but require review again after a rejected import.
                additions = [...batch];
                fileError =
                    err instanceof Error
                        ? err.message
                        : "Check the selected file.";
            }
        } finally {
            loadingFile = false;
        }
    }
    async function train() {
        if (pending || disabled || !allowed) return;
        const source = report;
        const here = () => active && allowed && report === source;
        pending = true;
        error = "";
        try {
            const response = await studio.post<Trial>(
                "/v1/data/datasets/" + source.dataset_id + "/cpu-trial",
                {
                    mode: source.cpu_trial,
                    expected_dev_sha256: source.dev_sha256,
                    approved: true,
                    include_examples: true,
                },
            );
            if (!here()) return;
            result = verifyTrial(response, source);
            await tick();
            title?.focus({ preventScroll: true });
            title?.scrollIntoView({ block: "nearest" });
        } catch {
            if (here())
                error =
                    "Couldn’t verify the trial. Check your connection and dataset, then retry.";
        } finally {
            pending = false;
        }
    }
</script>

{#if allowed}
    <section
        class="@container my-3 min-w-0 rounded-lg border bg-card text-sm"
        aria-label="CPU trial"
    >
        {#if !result}
            <div class="flex flex-wrap items-center gap-3 px-4 py-4">
                <CpuIcon class="size-5 shrink-0 text-muted-foreground" />
                <div class="min-w-0 flex-1 basis-60">
                    <h3 class="font-medium">
                        Try a small model on the workspace CPU
                    </h3>
                    <p
                        class="mt-1 text-xs leading-relaxed text-muted-foreground"
                    >
                        {report.previous_dataset
                            ? "Compare this version with the previous one on the same cases."
                            : report.cpu_trial === "records"
                              ? "Compare two ways to read the numbers in each record."
                              : "Compare a classifier with the most common training label."}
                        Train on {report.counts.train} examples and check {report
                            .counts.dev} development cases. No GPU or provider calls.
                        Weights are temporary.
                    </p>
                </div>
                <Button
                    onclick={() => train()}
                    disabled={disabled || pending}
                    size="sm"
                >
                    {#if pending}<LoaderIcon
                            class="size-4 motion-safe:animate-spin"
                        /> Training…{:else}Train and compare{/if}
                </Button>
            </div>
        {:else}
            {@const baseline = result.previous_dataset
                ? "Previous version"
                : result.mode === "labels"
                  ? "Most common label"
                  : "Nearby words"}
            {@const diff = result.candidate.correct - result.baseline.correct}
            {@const missed = result.dev - result.candidate.correct}
            <div class="grid min-w-0 gap-3 p-4">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <div>
                        <p class="mb-1 text-xs text-muted-foreground">
                            Workspace CPU · {result.evidence_kind ===
                            "synthetic"
                                ? "Synthetic data"
                                : "Reviewed data"}
                        </p>
                        <h3
                            class="scroll-mt-24 text-lg font-semibold tracking-tight outline-none"
                            tabindex="-1"
                            bind:this={title}
                        >
                            {#if diff === 0}Same score on {result.dev}
                                {result.dev === 1
                                    ? "case"
                                    : "cases"}{:else}{Math.abs(diff)}
                                {diff > 0 ? "more" : "fewer"} correct {Math.abs(
                                    diff,
                                ) === 1
                                    ? "answer"
                                    : "answers"}{/if}
                        </h3>
                    </div>
                    <div class="flex flex-wrap gap-3 text-xs tabular-nums">
                        <span class="text-success">{result.fixed} fixed</span>
                        <span
                            class={result.regressed
                                ? "text-destructive"
                                : "text-muted-foreground"}
                        >
                            {result.regressed} new {result.regressed === 1
                                ? "error"
                                : "errors"}
                        </span>
                    </div>
                </div>
                <div
                    class="grid min-w-0 grid-cols-[minmax(0,1fr)_auto_auto_auto] items-center gap-x-3 gap-y-2.5 text-xs tabular-nums @lg:gap-x-6"
                    role="table"
                    aria-label="Development scores"
                >
                    <div class="contents text-muted-foreground" role="row">
                        <span role="columnheader">Model</span><span
                            role="columnheader"
                        >
                            Correct
                        </span><span role="columnheader">p50</span><span
                            role="columnheader"
                        >
                            p95
                        </span>
                    </div>
                    {#each [result.baseline, result.candidate] as score, i (i)}
                        <div class="contents" role="row">
                            <div role="cell" class="min-w-0">
                                <div class="mb-1 font-medium">
                                    {i === 0
                                        ? baseline
                                        : methods[result.method]}
                                </div>
                                <div
                                    class="h-1.5 overflow-hidden rounded-sm bg-muted"
                                    aria-hidden="true"
                                >
                                    <div
                                        class={i === 0
                                            ? "h-full bg-muted-foreground/60"
                                            : "h-full bg-primary"}
                                        style:width={(score.correct /
                                            result.dev) *
                                            100 +
                                            "%"}
                                    ></div>
                                </div>
                            </div>
                            <span role="cell" class="text-right font-medium">
                                {score.correct}/{result.dev}
                                <span class="hidden @md:inline">
                                    ({Number(
                                        (
                                            (score.correct / result.dev) *
                                            100
                                        ).toFixed(1),
                                    )}%)
                                </span>
                            </span>
                            <span role="cell" class="text-right">
                                {time(score.p50_ms)}
                            </span>
                            <span role="cell" class="text-right">
                                {time(score.p95_ms)}
                            </span>
                        </div>
                    {/each}
                </div>
                {#if result.method === "order_tree"}
                    {@const unanswered = result.examples.filter(
                        (row) => row.candidate === null,
                    ).length}
                    <p class="rounded-md bg-muted/50 px-3 py-2 text-sm">
                        Learns how the stock balance affects each QA grade.
                        {#if unanswered}
                            {unanswered} cases lacked enough evidence for a decision
                            and count as errors.
                        {/if}
                    </p>
                {:else if result.rule}
                    {@const rule = result.rule}
                    <p
                        class="rounded-md bg-muted/50 px-3 py-2 text-sm wrap-anywhere"
                    >
                        <span class="font-medium">Learned rule</span> ·
                        <code>{rule.above}</code>
                        when {rule.left}
                        {rule.inclusive ? ">" : "≥"}
                        {rule.right}, otherwise <code>{rule.below}</code>.
                    </p>
                {/if}
                <p class="text-xs leading-relaxed text-muted-foreground">
                    Fit in {time(result.fit_ms)} on {result.train} examples. Times
                    measure CPU predictions only.
                    {result.test_reserved} reserved for final testing. No model saved
                    or deployed.
                </p>
                {#if result.new_wording}
                    {@const fresh = result.new_wording}
                    <div
                        class="rounded-md bg-muted/60 px-3 py-2 text-sm leading-relaxed"
                    >
                        {#if fresh.count}
                            <span class="font-medium">New wording</span>
                            · {fresh.candidate_correct}/{fresh.count} correct, compared
                            with
                            {fresh.baseline_correct}/{fresh.count} for the baseline.
                        {:else}
                            <span class="font-medium">No new wording.</span>
                            All development cases follow a training pattern. Try a
                            different phrasing below.
                        {/if}
                        <p class="text-xs text-muted-foreground">
                            This check ignores numbers, spacing and
                            capitalization.
                        </p>
                    </div>
                {/if}
                {#if result.regressed}
                    <p class="text-xs text-warning">
                        Review the new errors before using this approach.
                    </p>
                {:else if result.dev < 20 && result.new_wording?.count !== 0}
                    <p class="text-xs text-muted-foreground">
                        Small sample. Check more cases before relying on this
                        result.
                    </p>
                {/if}
                <div class="flex flex-wrap gap-2">
                    <Button
                        variant={tab === "inspect" ? "secondary" : "outline"}
                        size="sm"
                        aria-expanded={tab === "inspect"}
                        disabled={pending || disabled}
                        onclick={() => toggle("inspect")}
                    >
                        {missed ? "Review errors" : "Review cases"}
                    </Button>
                    <Button
                        variant={tab === "predict" ? "secondary" : "outline"}
                        size="sm"
                        aria-expanded={tab === "predict"}
                        disabled={pending || disabled}
                        onclick={() => toggle("predict")}
                    >
                        Try an input
                    </Button>
                    {#if !locked && additions.length < capacity}
                        <Button
                            variant="outline"
                            size="sm"
                            disabled={pending || disabled || loadingFile}
                            onclick={() => picker?.click()}
                        >
                            {loadingFile
                                ? "Checking file…"
                                : "Upload corrections"}
                        </Button>
                        <input
                            type="file"
                            hidden
                            aria-label="Training corrections file"
                            bind:this={picker}
                            accept=".csv,.tsv,.json,.jsonl,.ndjson"
                            onchange={(event) => {
                                const el = event.currentTarget;
                                const file = el.files?.[0];
                                el.value = "";
                                if (file) void addFile(file);
                            }}
                        />
                    {/if}
                </div>
                {#if fileError && !locked}<p
                        role="alert"
                        class="text-xs text-destructive"
                    >
                        {fileError}
                    </p>{/if}
            </div>
            {#if tab === "inspect"}
                <TrialCases examples={result.examples} useInput={edit} />
            {:else if tab === "predict"}
                <TrialPrediction
                    {result}
                    {baseline}
                    initial={input}
                    disabled={disabled || loadingFile}
                    {additions}
                    {capacity}
                    {locked}
                    onadd={(row) => {
                        fileError = "";
                        additions = [...additions, row];
                    }}
                />
            {/if}
            {#if additions.length}
                <div bind:this={review} tabindex="-1" class="min-w-0">
                    <TrialRevision
                        {report}
                        {result}
                        disabled={disabled || loadingFile}
                        {additions}
                        {onadopt}
                        bind:locked
                        remove={(row) => {
                            fileError = "";
                            additions = row
                                ? additions.filter((r) => r !== row)
                                : [];
                        }}
                    />
                </div>
            {/if}
        {/if}
        {#if error}<p role="alert" class="px-4 pb-4 text-xs text-destructive">
                {error}
            </p>{/if}
    </section>
{/if}
