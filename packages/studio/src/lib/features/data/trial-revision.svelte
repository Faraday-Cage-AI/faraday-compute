<script lang="ts">
    import { onDestroy, tick, untrack } from "svelte";
    import { resolve } from "$app/paths";
    import { ApiError } from "#lib/api/errors.ts";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import TrialChecks from "./trial-checks.svelte";
    import { verifyChecks, reviewOrder } from "./trial-checks.ts";
    import { hashGroup } from "./upload.ts";
    import type { EvalCheck } from "./eval-check.ts";
    import type { Trial } from "./cpu-trial.ts";
    import type { DataArtifact } from "./types.ts";
    import {
        verifyRevision,
        type Addition,
        type Revision,
    } from "./trial-revision.ts";
    let {
        report,
        result,
        disabled,
        additions,
        onadopt,
        remove,
        locked = $bindable(),
    }: {
        report: EvalCheck;
        result: Trial;
        disabled: boolean;
        additions: Addition[];
        onadopt?: (dataset: DataArtifact) => Promise<void>;
        remove: (row?: Addition) => void;
        locked: boolean;
    } = $props();
    const studio = useStudio();
    const epoch = untrack(() => studio.epoch);
    const synthetic = $derived(result.evidence_kind === "synthetic");
    let reviewer = $state(
        untrack(
            () => studio.session?.email || (synthetic ? "operator-token" : ""),
        ),
    );
    let approved = $state.raw<Addition[]>();
    let checks = $state.raw<Addition[] | null>([]);
    let pending = $state(false);
    let error = $state("");
    let preview = $state.raw<Revision>();
    let heading = $state<HTMLElement>();
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    function edit() {
        locked = false;
        error = "";
        approved = undefined;
        preview = undefined;
    }
    async function run() {
        const batch = additions,
            source = result,
            prior = preview,
            identity = reviewer.trim();
        const here = () =>
            alive &&
            studio.connected &&
            studio.epoch === epoch &&
            result === source &&
            batch === additions &&
            source.dataset_id === report.dataset_id;
        if (
            pending ||
            disabled ||
            !here() ||
            !identity ||
            approved !== batch ||
            checks === null ||
            prior?.saved
        )
            return;
        pending = locked = true;
        error = "";
        try {
            const project = (items: Addition[]) =>
                Promise.all(
                    items.map(async ({ prompt, answer, group }) => ({
                        prompt,
                        answer,
                        ...(group ? { group: await hashGroup(group) } : {}),
                    })),
                );
            const rows = await project(batch);
            const validationRows = prior ? [] : await project(checks);
            if (!here() || disabled) return;
            const response = await studio.post<Revision>(
                "/v1/data/datasets/" +
                    source.dataset_id +
                    "/cpu-revisions" +
                    (prior ? "" : "/preview"),
                {
                    mode: source.mode,
                    expected_dev_sha256: source.dev_sha256,
                    evidence_kind: source.evidence_kind,
                    approved_for_training: true,
                    approved_by: identity,
                    include_examples: true,
                    rows,
                    ...(validationRows.length
                        ? {
                              checks: validationRows,
                              approved_for_evaluation: true,
                          }
                        : {}),
                    ...(prior
                        ? {
                              preview_id: prior.preview_id,
                              approve_storage: true,
                          }
                        : {}),
                },
            );
            if (!here()) return;
            verifyChecks(response.validation, validationRows);
            verifyRevision(response, report, source, batch.length, prior);
            // On save, retain only the already verified in-tab comparison.
            preview = prior
                ? { ...response, validation: prior.validation }
                : response;
            await tick();
            heading?.focus({ preventScroll: true });
            heading?.scrollIntoView({ block: "nearest" });
            if (prior && here()) {
                try {
                    await studio.refresh();
                } catch {
                    error = "Saved. Refresh Data to see the new version.";
                }
            }
        } catch (err) {
            if (!here()) return;
            error = prior
                ? "Couldn’t verify the save. Check Data for this version before retrying."
                : err instanceof ApiError && err.status === 409
                  ? "Check for a repeated input, group or order number. Use new cases with the same fields and labels."
                  : "Couldn’t preview this version. Check your access, remove private details and retry.";
        } finally {
            if (alive) {
                pending = false;
                locked = !!preview;
            }
        }
    }
</script>

<section
    aria-label="Training review"
    class="grid min-w-0 gap-3 border-t p-4 text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <h4
            tabindex="-1"
            bind:this={heading}
            class="min-w-0 font-medium wrap-anywhere"
        >
            {#if preview?.saved}{preview.name} saved
            {:else if preview}Version {preview.version} preview
            {:else}Review {additions.length} new {additions.length === 1
                    ? "example"
                    : "examples"}{/if}
        </h4>
        {#if !preview}
            <Button
                size="sm"
                variant="ghost"
                disabled={disabled || pending}
                onclick={() => {
                    edit();
                    remove();
                }}
            >
                Discard all
            </Button>
        {/if}
    </div>
    {#if !preview}
        <ul class="max-h-60 min-w-0 divide-y overflow-auto rounded-md border">
            {#each additions as row (row.prompt)}
                <li class="flex flex-wrap items-center gap-2 p-3">
                    <div
                        class="grid min-w-0 grow basis-48 gap-1 text-xs wrap-anywhere"
                    >
                        <span class="whitespace-pre-wrap">{row.prompt}</span>
                        <span class="font-medium">
                            Correct answer · <code>{row.answer}</code>
                        </span>
                    </div>
                    <Button
                        size="sm"
                        variant="ghost"
                        disabled={pending || disabled}
                        onclick={() => {
                            edit();
                            remove(row);
                        }}
                    >
                        Remove
                    </Button>
                </li>
            {/each}
        </ul>
        <TrialChecks
            cases={checks}
            {synthetic}
            disabled={pending || disabled}
            onchange={(rows) => {
                checks = rows;
                approved = undefined;
                error = "";
            }}
        />
        <label class="grid min-w-0 gap-1 text-xs">
            Reviewed by
            <input
                disabled={disabled || pending}
                class="h-9 min-w-0 rounded-md border bg-background px-2 text-sm"
                maxlength="160"
                bind:value={reviewer}
                oninput={() => (approved = undefined)}
            />
        </label>
        <label class="flex items-start gap-2 text-xs leading-relaxed">
            <input
                type="checkbox"
                class="mt-0.5"
                disabled={pending || disabled}
                checked={approved === additions}
                onchange={(e) =>
                    (approved = e.currentTarget.checked
                        ? additions
                        : undefined)}
            />
            I approve these independent {synthetic ? "synthetic" : "company"} examples
            for training. None came from the development or test sets.
            {#if checks?.length}I approve the {checks.length} separate {checks.length ===
                1
                    ? "case"
                    : "cases"} for temporary evaluation only.{/if}
        </label>
        <div class="flex flex-wrap items-center gap-3">
            <Button
                size="sm"
                disabled={disabled ||
                    pending ||
                    checks === null ||
                    approved !== additions ||
                    !reviewer.trim()}
                onclick={run}
            >
                {pending ? "Training…" : "Preview retraining"}
            </Button>
            <span class="text-xs text-muted-foreground">
                Temporary CPU run · Nothing saved
            </span>
        </div>
    {:else}
        {@const scores = preview.comparison}
        {@const changes = reviewOrder(
            scores.examples.filter(
                (row) => row.baseline_correct !== row.candidate_correct,
            ),
        )}
        {#if preview.validation}
            <TrialChecks
                cases={checks}
                {synthetic}
                disabled
                validation={preview.validation}
                labels={scores.mode === "labels"}
                onchange={() => {}}
            />
        {/if}
        <div class="grid min-w-0 gap-2 @md:grid-cols-2" role="status">
            <div class="rounded-md border p-3">
                <p class="text-xs text-muted-foreground">
                    Same {scores.dev} development cases
                </p>
                <p class="my-1 text-lg font-medium tabular-nums">
                    {scores.baseline.correct}/{scores.dev} → {scores.candidate
                        .correct}/{scores.dev}
                </p>
                <p class="text-xs">
                    {scores.fixed} fixed · {scores.regressed} new {scores.regressed ===
                    1
                        ? "error"
                        : "errors"}
                </p>
            </div>
            <div class="rounded-md bg-muted/60 p-3">
                <p class="text-xs text-muted-foreground">Added to training</p>
                <p class="my-1 text-lg font-medium tabular-nums">
                    {preview.practice_before}/{preview.added} → {preview.practice_after}/{preview.added}
                </p>
                <p class="text-xs">Practice only · Excluded from scores</p>
            </div>
        </div>
        {#if changes.length}
            <details class="min-w-0 text-xs">
                <summary class="cursor-pointer font-medium">
                    Review changed outcomes ({changes.length})
                </summary>
                <ul class="max-h-60 divide-y overflow-auto">
                    {#each changes as row, i (i)}
                        <li class="grid gap-1 py-2 wrap-anywhere">
                            <span
                                class={row.candidate_correct
                                    ? "text-success"
                                    : "text-destructive"}
                            >
                                {row.candidate_correct ? "Fixed" : "New error"}
                            </span>
                            <span>{row.input}</span>
                            <code>
                                {row.baseline ?? "No answer"} → {row.candidate ??
                                    "No answer"}
                            </code>
                            <span>Expected · {row.expected}</span>
                        </li>
                    {/each}
                </ul>
            </details>
        {/if}
        {#if scores.regressed || preview.validation?.regressed}
            <p class="text-xs text-warning">
                There are new errors. Review the changes before using this
                version.
            </p>
        {:else if scores.fixed === 0 && !preview.validation}
            <p class="text-xs text-muted-foreground">
                Development accuracy is unchanged. Try fresh cases to check
                whether the model improved.
            </p>
        {/if}
        <p class="text-xs text-muted-foreground">
            {preview.saved
                ? "Original dataset preserved."
                : "Saving creates a separate dataset."}
            {scores.test_reserved} test cases untouched. No model deployed.
        </p>
        <div class="flex flex-wrap gap-2">
            {#if preview.saved && preview.dataset}
                {@const dataset = preview.dataset}
                {#if onadopt}
                    <Button
                        size="sm"
                        disabled={pending || disabled}
                        onclick={() => onadopt?.(dataset)}
                    >
                        Open new version
                    </Button>
                {/if}
                <a
                    class="inline-flex items-center px-2 text-xs font-medium text-primary underline-offset-4 hover:underline"
                    onclick={() => (studio.dataTab = "datasets")}
                    href={resolve("/(app)/data")}
                >
                    View in Data
                </a>
                <Button
                    variant="ghost"
                    size="sm"
                    disabled={pending || disabled}
                    onclick={() => {
                        edit();
                        remove();
                    }}
                >
                    Done
                </Button>
            {:else}
                <Button
                    size="sm"
                    variant={scores.regressed || preview.validation?.regressed
                        ? "outline"
                        : "default"}
                    disabled={pending || disabled}
                    onclick={run}
                >
                    {pending ? "Saving…" : "Save new version"}
                </Button>
                <Button
                    size="sm"
                    variant="ghost"
                    disabled={pending || disabled}
                    onclick={edit}
                >
                    Edit examples
                </Button>
            {/if}
        </div>
    {/if}
    {#if error}<p class="text-xs text-destructive" role="alert">{error}</p>{/if}
</section>
