<script lang="ts">
    import { checkpointTraining, recoveredGrade } from "./session.ts";
    import { distinguish, modelChoice, modelName } from "./identity.ts";
    import { onMount, onDestroy, untrack } from "svelte";
    import { displayAccount } from "#lib/features/training/customer-compute.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import { inScope } from "./inventory.ts";
    import ArrowLeftRight from "@lucide/svelte/icons/arrow-left-right";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as NativeSelect from "#lib/components/ui/native-select/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import { openSavedServing } from "#lib/features/training/serving.ts";
    import Recheck from "./recheck.svelte";
    import EvaluationDifferences from "./evaluation-differences.svelte";
    import MatchedEvaluation from "./matched-evaluation.svelte";
    import { canMatch, reusableTest } from "./matched-test.ts";
    import CheckpointTable from "./checkpoint-table.svelte";
    import { canServeTrainedModel } from "./status.ts";
    import {
        accuracy,
        maxCandidates,
        ms,
        points,
        price,
        readBase,
        readChoices,
        readComparison,
        readModel,
        reasonText,
        startupShare,
        recordedPrice,
        chargeDetails,
        type Comparison,
        type Observation,
    } from "./comparison.ts";
    import type { TrainedModel } from "./types.ts";

    let { detail }: DetailViewProps = $props();
    const studio = useStudio();
    const epoch = studio.epoch;
    const key = $props.id();
    const dataset = untrack(() => detail.params?.dataset);
    const picked = untrack(() => {
        const { id, candidate, others } = detail.params ?? {};
        return [id, candidate, ...(others?.split(",") ?? [])].filter(
            (id): id is string => !!id,
        );
    });
    const group =
        !!untrack(() => detail.params?.inventory) && picked.length > 2;
    const inventory = untrack(() =>
        dataset !== undefined
            ? { query: "", filters: { dataset_id: dataset } }
            : detail.params?.inventory
              ? {
                    query: studio.modelInventory.query,
                    filters: { ...studio.modelInventory.filters },
                }
              : undefined,
    );
    const filtered = !!(
        inventory &&
        (inventory.query || Object.keys(inventory.filters).length)
    );
    let choices = $state<TrainedModel[]>([]);
    const qualifiers = $derived(distinguish(choices, modelName));
    let before = $state<number | null>(null);
    let many = $state(false);
    let baseline = $state("");
    let candidate = $state("");
    const baseId = "base";
    const againstBase = $derived(baseline === baseId);
    let latest = $state(false);
    let pairChoice = $state<boolean>();
    let loading = $state(true);
    let pending = $state(false);
    let listError = $state("");
    let skipped = $state(0);
    let error = $state("");
    let result = $state<Comparison | null>(null);
    let matched = $state<"review" | "scores" | null>(null);
    let request = 0;
    let checking = $state<TrainedModel | null>(null);
    let alive = true;
    const current = () =>
        alive &&
        studio.connected &&
        studio.epoch === epoch &&
        studio.detail?.key === detail.key;
    const find = (id: string) => choices.find((m) => m.id === id);
    onDestroy(() => {
        alive = false;
    });
    onMount(() => {
        void load();
    });

    function openTable() {
        request++;
        pending = false;
        error = "";
        checking = null;
        result = null;
        many = true;
    }

    function clearChoices() {
        request++;
        many = false;
        choices = [];
        before = null;
        skipped = 0;
        result = null;
        baseline = candidate = "";
        pending = false;
        checking = null;
        if (detail.params?.inventory) {
            const list = studio.modelInventory;
            list.items = list.items.filter((m) => !picked.includes(m.id));
        }
        listError =
            "Couldn’t load saved models. Check workspace access and try again.";
    }

    async function load() {
        loading = true;
        listError = "";
        try {
            if (dataset !== undefined && !/^[a-f0-9]{64}$/.test(dataset))
                throw new Error("Invalid dataset version.");
            if (
                group &&
                (picked.length > maxCandidates + 1 ||
                    new Set(picked).size !== picked.length ||
                    picked.some((id) => !/^[a-f0-9]{32}$/.test(id)))
            )
                throw new Error("Invalid checkpoint selection.");
            const page = await readChoices(studio, before, inventory);
            if (!current()) return;
            const fixed = detail.params?.id;
            const right = detail.params?.candidate;
            // A selected checkpoint may be several pages back. Never silently
            // replace it with another run of the same name.
            const ids = before ? [baseline, candidate] : picked;
            const missing = ids.filter(
                (id): id is string =>
                    !!id &&
                    id !== baseId &&
                    !page.choices.some((m) => m.id === id),
            );
            const selected = await Promise.all(
                missing.map((id) => readModel(studio, id)),
            );
            if (!current()) return;
            if (
                inventory &&
                selected.some((m) => !inScope(m, inventory.filters))
            )
                throw new Error("Checkpoint access changed.");
            page.choices.unshift(...selected);
            if (!before && fixed) baseline = fixed;
            if (group) {
                // Keep the exact rows in click order. Never fill the table with
                // unselected models just because they fit on the same page.
                choices = picked.map((id) => {
                    const item = page.choices.find((m) => m.id === id);
                    if (!item) throw new Error("Checkpoint unavailable.");
                    return item;
                });
                candidate = picked[1];
                openTable();
                return;
            }
            choices = [
                ...new Map(
                    [...choices, ...page.choices].map((m) => [m.id, m]),
                ).values(),
            ];
            if (!before && fixed && right) void compare(fixed, right);
            else if (!before && fixed && detail.params?.base === "true")
                void compare(baseId, fixed, true);
            else if (dataset && !before && !page.cursor && !page.errors) {
                // Newest first. Only preselect when the whole set fits on this page.
                const [newest, older] = choices;
                if (choices.length > 2 && choices.length <= maxCandidates + 1)
                    openTable();
                else if (choices.length === 2)
                    void compare(older.id, newest.id);
                else if (choices.length === 1 && newest.base_sha256)
                    void compare(baseId, newest.id);
            }
            before = page.cursor;
            skipped += page.errors;
        } catch {
            if (current()) clearChoices();
        } finally {
            if (current()) loading = false;
        }
    }

    async function compare(left: string, right: string, useLatest?: boolean) {
        const sequence = ++request;
        matched = null;
        many = false;
        checking = null;
        baseline = left;
        candidate = right;
        const a = find(left),
            b = find(right);
        // Default each new pair to recovered grades until the user explicitly
        // chooses a score view. Base comparisons have their own toggle.
        const showLatest =
            useLatest ??
            (a && b
                ? (pairChoice ?? !!(recoveredGrade(a) || recoveredGrade(b)))
                : false);
        latest = showLatest;
        result = null;
        pending = false;
        error = "";
        if ((!a && left !== baseId) || !b || left === right) return;
        pending = true;
        try {
            const data = a
                ? await readComparison(studio, a, b, showLatest)
                : await readBase(studio, b, showLatest);
            if (current() && sequence === request) result = data;
        } catch (e) {
            if (!current() || sequence !== request) return;
            if (
                inventory &&
                e instanceof ApiError &&
                [403, 404, 409].includes(e.status ?? 0)
            ) {
                clearChoices();
                return;
            }
            error =
                "The saved results couldn’t be verified. Check access to both models or retry.";
        } finally {
            if (current() && sequence === request) pending = false;
        }
    }

    async function review(side: Observation) {
        const seq = request;
        const m = await readModel(studio, side.run_id);
        if (!current() || seq !== request) return;
        if (inventory && !inScope(m, inventory.filters)) {
            clearChoices();
            return;
        }
        if (m.model_sha256 !== side.model_sha256)
            throw new Error("The saved weights changed. Refresh the model.");
        const session = m.serving_session || m.serving.session_id;
        if (session || m.serving.available)
            openManagedRun(studio, { id: session || m.id });
        else if (studio.managed.catalog?.evaluation_only?.checkpoint)
            throw new Error("This session has ended. Reopen the comparison.");
        else if (canServeTrainedModel(m, studio.managed.catalog))
            openSavedServing(studio, m);
        else
            throw new Error(
                "This checkpoint is unavailable for a new session.",
            );
    }
</script>

{#snippet selector(label: string, first: boolean)}
    <label
        class="grid min-w-0 flex-1 gap-1.5 text-sm font-medium"
        for="{key}-{label}"
    >
        {label}
        <NativeSelect.Root
            id="{key}-{label}"
            class="w-full min-w-0"
            value={first ? baseline : candidate}
            disabled={!choices.length || loading}
            onchange={(e) =>
                first
                    ? compare(e.currentTarget.value, candidate)
                    : compare(
                          baseline,
                          e.currentTarget.value,
                          againstBase ? latest : undefined,
                      )}
        >
            <NativeSelect.Option value="">Select a model</NativeSelect.Option>
            {#each choices as model (model.id)}
                <NativeSelect.Option
                    value={model.id}
                    disabled={model.id === (first ? candidate : baseline) ||
                        (againstBase && !model.base_sha256)}
                >
                    {modelChoice(model, qualifiers.get(model.id))}
                </NativeSelect.Option>
            {/each}
        </NativeSelect.Root>
    </label>
{/snippet}

{#snippet record(side: Observation, label: string)}
    <Button
        size="sm"
        variant="link"
        class="h-auto max-w-full p-0 text-xs whitespace-normal"
        aria-label="View run for {label}"
        onclick={() => openManagedRun(studio, { id: side.evaluation_run_id })}
    >
        <span>View run</span><span aria-hidden="true" class="max-sm:hidden">
            ↗
        </span>
    </Button>
    {#if side.run_id !== side.evaluation_run_id}<small class="block">
            Recheck
        </small>{/if}
{/snippet}

<div class="flex min-w-0 flex-col gap-4">
    {#if dataset}
        <p class="text-sm text-muted-foreground">
            {#if choices[0]?.source.name}
                <span class="font-medium break-all text-foreground">
                    {choices[0].source.name}
                </span> ·
            {/if}
            Only checkpoints trained on this version.
        </p>
    {:else if group}
        <p class="text-xs text-muted-foreground">
            {picked.length} checkpoints selected in Models.
        </p>
    {:else if filtered}
        <p class="text-xs text-muted-foreground">
            Showing matches from Models.
        </p>
    {/if}
    {#if choices.some((m) => m.base_sha256) || choices.length >= 3}
        <div
            class="flex flex-wrap gap-1"
            role="group"
            aria-label="Comparison type"
        >
            <Button
                size="sm"
                variant={many || againstBase ? "ghost" : "secondary"}
                class="max-sm:px-2"
                aria-pressed={!many && !againstBase}
                onclick={() => {
                    if (againstBase) void compare(candidate, "");
                    else if (many) void compare(baseline, candidate, latest);
                }}
            >
                <span>Two <span class="max-sm:sr-only">checkpoints</span></span>
            </Button>
            {#if choices.length >= 3}
                <Button
                    size="sm"
                    variant={many ? "secondary" : "ghost"}
                    class="max-sm:px-2"
                    aria-pressed={many}
                    disabled={loading}
                    onclick={() => {
                        if (!many) openTable();
                    }}
                >
                    <span>
                        Several <span class="max-sm:sr-only">checkpoints</span>
                    </span>
                </Button>
            {/if}
            {#if choices.some((m) => m.base_sha256)}
                <Button
                    size="sm"
                    variant={!many && againstBase ? "secondary" : "ghost"}
                    class="max-sm:px-2"
                    aria-pressed={!many && againstBase}
                    onclick={() => {
                        if (many || !againstBase)
                            void compare(
                                baseId,
                                candidate ||
                                    baseline ||
                                    choices.find((m) => m.base_sha256)?.id ||
                                    "",
                                true,
                            );
                    }}
                >
                    Original base
                </Button>
            {/if}
        </div>
    {/if}
    {#if many}
        <CheckpointTable
            {choices}
            initial={againstBase ? candidate : baseline}
            initialCandidate={candidate}
            complete={!before && !skipped}
            useLatest={latest}
            {current}
            unavailable={clearChoices}
            pair={compare}
        />
    {:else}
        <div class="flex flex-col gap-2 sm:flex-row sm:items-end">
            {#if againstBase}
                {@render selector("Checkpoint", false)}
                <div class="grid flex-1 gap-1.5 text-sm">
                    <span class="font-medium">Original base</span>
                    <span class="min-h-9 py-2 break-all text-muted-foreground">
                        {find(candidate)?.base_model ?? "Choose a checkpoint"}
                    </span>
                </div>
            {:else}
                {@render selector("Baseline", true)}
                <Button
                    aria-label="Swap models"
                    title="Swap models"
                    variant="outline"
                    size="icon"
                    class="self-center max-sm:rotate-90 sm:self-end"
                    disabled={!baseline || !candidate}
                    onclick={() => compare(candidate, baseline, latest)}
                >
                    <ArrowLeftRight />
                </Button>
                {@render selector("Candidate", false)}
            {/if}
        </div>
    {/if}
    {#if loading}
        <span role="status" class="text-sm text-muted-foreground">
            Loading saved models…
        </span>
    {:else if listError}
        <div role="alert" class="text-sm">
            {listError}
            <Button variant="link" size="sm" onclick={load}>
                Retry loading
            </Button>
        </div>
    {:else if before}
        <Button class="self-start" size="sm" variant="outline" onclick={load}>
            Load more models
        </Button>
    {:else if dataset && !choices.length}
        <p class="text-sm text-muted-foreground">
            No language model checkpoints are available for this dataset
            version.
        </p>
    {:else if choices.length < 2 && !againstBase}
        <p class="text-sm text-muted-foreground">
            {choices[0]?.base_sha256
                ? "Choose Original base to compare your checkpoint with its starting weights."
                : "You need two saved language models with access to their source data."}
        </p>
    {/if}
    {#if skipped}<p class="text-sm" role="alert">
            {skipped} model records couldn’t be verified.
        </p>{/if}
    {#if result && !many && !pending && !error && !againstBase}
        {@const left = find(baseline)}
        {@const right = find(candidate)}
        {@const first = checkpointTraining(left)}
        {@const second = checkpointTraining(right)}
        {#if first || second}
            <section
                aria-label="Training settings"
                class="grid min-w-0 gap-1 text-xs text-muted-foreground"
            >
                {#if first === second}
                    <p><strong>Both checkpoints</strong> · {first}</p>
                {:else}
                    <p>
                        <strong>Baseline</strong> · {first ||
                            "Settings unavailable"}
                    </p>
                    <p>
                        <strong>Candidate</strong> · {second ||
                            "Settings unavailable"}
                    </p>
                {/if}
                {#if left?.base_sha256 && left.base_sha256 === right?.base_sha256 && left.metadata?.starting_point === "base" && right.metadata?.starting_point === "base"}
                    <p>
                        {#if studio.managed.catalog?.evaluation_only?.base === false}
                            <strong>Original base</strong> shows saved scores. This
                            pool can’t start a new base evaluation.
                        {:else}
                            Choose <strong>Original base</strong> to check the change
                            from the untuned model.
                        {/if}
                    </p>
                {/if}
            </section>
        {/if}
    {/if}
    {#if pending}
        <p role="status" class="text-sm">Checking saved evaluations…</p>
    {:else if error}
        <div role="alert" class="text-sm">
            {error}<Button
                variant="link"
                size="sm"
                onclick={() => compare(baseline, candidate, latest)}
            >
                Retry comparison
            </Button>
        </div>
    {:else if result && matched === "review" && find(baseline) && find(candidate)}
        <MatchedEvaluation
            a={find(baseline)!}
            b={find(candidate)!}
            original={result}
            {qualifiers}
            {current}
            close={() => {
                matched = null;
            }}
            complete={(pair) => {
                result = pair;
                matched = "scores";
            }}
        />
    {:else if result}
        {@const a = result.baseline}
        {@const b = result.candidate}
        {@const diff = result.difference}
        {@const labels = againstBase
            ? ["Base", "Checkpoint"]
            : ["Baseline", "Candidate"]}
        {@const rechecked = a.has_recheck || b.has_recheck}
        {@const checks = studio.managed.catalog?.evaluation_only?.checkpoint}
        {@const canRecheck =
            !matched && !againstBase && !diff && (!rechecked || latest)}
        {@const reusable =
            canRecheck &&
            checks &&
            ["admin", "operator"].includes(
                studio.workspace?.workspace_role ?? "",
            ) &&
            studio.managed.catalog?.execution === "aws-sagemaker" &&
            !studio.managed.catalog.customer_compute &&
            reusableTest(find(baseline), find(candidate), result)}
        <div class="flex flex-wrap items-center justify-between gap-2 text-sm">
            <strong>
                {matched === "scores"
                    ? "Matched evaluation results"
                    : againstBase
                      ? latest
                          ? "Latest base and checkpoint scores"
                          : "Latest base and original checkpoint score"
                      : latest
                        ? "Latest evaluations"
                        : "Original evaluations"}
            </strong>
            {#if matched === "scores"}
                <Button
                    size="sm"
                    variant="outline"
                    onclick={() => compare(baseline, candidate, latest)}
                >
                    Back to saved results
                </Button>
            {:else if rechecked}
                <Button
                    size="sm"
                    variant="outline"
                    onclick={() => {
                        if (!againstBase) pairChoice = !latest;
                        void compare(baseline, candidate, !latest);
                    }}
                >
                    {againstBase
                        ? latest
                            ? "Original checkpoint score"
                            : "Latest checkpoint score"
                        : latest
                          ? "Show originals"
                          : "Use latest rechecks"}
                </Button>
            {/if}
        </div>
        {#if !diff}
            <div
                role="status"
                class="rounded-md border bg-muted/40 p-3 text-sm"
            >
                <strong>Results can’t be ranked</strong>
                <p class="text-muted-foreground">
                    {result.reasons.map(reasonText).join(" ")}
                </p>
                {#if result.reasons.includes("different_settings")}
                    <EvaluationDifferences
                        baseline={a}
                        candidate={b}
                        {labels}
                    />
                {/if}
                {#if !againstBase && !matched && canMatch(find(baseline), find(candidate), result)}
                    <Button
                        size="sm"
                        class="mt-3"
                        variant={reusable ? "outline" : "default"}
                        onclick={() => {
                            checking = null;
                            matched = "review";
                        }}
                    >
                        {reusable
                            ? "View test for this pair"
                            : "Match test settings"}
                    </Button>
                {/if}
            </div>
        {:else}
            <p class="text-sm" role="status">
                Same test cases, settings and grader. {againstBase
                    ? "Change is checkpoint minus base."
                    : "Change is candidate minus baseline."}
            </p>
        {/if}
        {#if canRecheck && (reusable || result.reasons.every( (r) => ["missing_grader", "different_graders", "unverified_receipt"].includes(r) ))}
            {@const eligible = [a, b].filter((s) => {
                const m = find(s.run_id);
                return (
                    m &&
                    s.gate_passed === true &&
                    (m.serving_session ||
                        m.serving.session_id ||
                        m.serving.available ||
                        (canServeTrainedModel(m, studio.managed.catalog) &&
                            (!checks ||
                                (m.base_sha256 &&
                                    m.evaluation?.dataset_sha256 &&
                                    m.evaluation.dataset_sha256 ===
                                        s.test_sha256))))
                );
            })}
            {#if checking && checks}
                <Recheck
                    model={checking}
                    scored
                    pair={{
                        qualifier: qualifiers.get(checking.id),
                        side:
                            checking.id === baseline ? "Baseline" : "Candidate",
                        close: () => (checking = null),
                    }}
                />
            {:else if eligible.length}
                <div class="flex flex-wrap gap-2 border-t pt-3">
                    <p class="w-full text-sm">
                        {reusable
                            ? "Recheck each model once. You can reuse its score in other comparisons on the same test. The GPU stops after grading."
                            : checks
                              ? "Recheck each eligible model on the same test cases. The GPU stops after grading."
                              : "A new inference session rechecks saved weights. Review each quote before starting."}
                    </p>
                    {#each eligible as side (side.run_id)}
                        {@const m = find(side.run_id)!}
                        {@const session =
                            m.serving_session ||
                            m.serving.session_id ||
                            m.serving.available}
                        {@const label =
                            side.run_id === baseline ? "Baseline" : "Candidate"}
                        {#if checks && !session}
                            <Button
                                variant="outline"
                                size="sm"
                                disabled={!!studio.managed.pending}
                                onclick={() => (checking = m)}
                            >
                                Review evaluation · {label}
                            </Button>
                        {:else}
                            <ActionButton
                                variant="outline"
                                size="sm"
                                action={() => review(side)}
                            >
                                {session ? "View session" : "Review cost"} · {label}
                            </ActionButton>
                        {/if}
                    {/each}
                </div>
            {/if}
        {/if}
        <table
            class="w-full table-fixed text-left text-sm [overflow-wrap:anywhere] tabular-nums"
        >
            <caption class="sr-only">Saved evaluation results</caption>
            <thead>
                <tr>
                    <th scope="col">Metric</th><th scope="col">
                        {againstBase ? "Base" : "Baseline"}
                    </th><th scope="col">
                        {againstBase ? "Checkpoint" : "Candidate"}
                    </th>{#if diff}<th scope="col">Change</th>{/if}
                </tr>
            </thead>
            <tbody>
                <tr>
                    <th scope="row">Correct</th>
                    {#each [a, b] as side (side.run_id)}
                        <td>
                            {#if side.scores}{side.scores.passed} / {side.scores
                                    .total}<strong class="block">
                                    {accuracy(side)}
                                </strong>{:else}—{/if}
                        </td>
                    {/each}
                    {#if diff}<td>{points(diff.accuracy_points)}</td>{/if}
                </tr>
                {#each ["p50_ms", "p95_ms"] as field (field)}
                    <tr>
                        <th scope="row">
                            {field === "p50_ms" ? "P50" : "P95"} latency
                        </th>
                        {#each [a, b] as side (side.run_id)}
                            <td>
                                {ms(
                                    field === "p50_ms"
                                        ? side.scores?.p50_ms
                                        : side.scores?.p95_ms,
                                )}
                            </td>
                        {/each}
                        {#if diff}<td>
                                {ms(
                                    field === "p50_ms"
                                        ? diff.p50_ms
                                        : diff.p95_ms,
                                    true,
                                )}
                            </td>{/if}
                    </tr>
                {/each}
                {#each ["estimated_usd_per_correct", "estimated_usd_per_correct_with_startup"] as const as field (field)}
                    <tr class="cost">
                        <th scope="row">
                            {field === "estimated_usd_per_correct"
                                ? "Eval only / correct"
                                : "With startup / correct"}
                        </th>
                        {#each [a, b] as side, i (side.run_id)}
                            <td>
                                <span aria-hidden="true">
                                    {labels[i]}
                                </span>{price(side.scores?.[field])}
                            </td>
                        {/each}
                        {#if diff}<td>
                                <span aria-hidden="true">Change</span>{price(
                                    diff[field],
                                    true,
                                )}
                            </td>{/if}
                    </tr>
                {/each}
                {#if a.scores?.serving_charge || b.scores?.serving_charge}
                    <tr class="cost">
                        <th scope="row">Recorded / correct</th>
                        {#each [a, b] as side, i (side.run_id)}
                            <td>
                                <span aria-hidden="true">
                                    {labels[i]}
                                </span>{recordedPrice(side)}
                            </td>
                        {/each}
                        {#if diff}<td>
                                <span aria-hidden="true">Change</span>{price(
                                    diff.recorded_usd_per_correct,
                                    true,
                                )}
                            </td>{/if}
                    </tr>
                {/if}
                <tr>
                    <th scope="row">Evaluation</th>
                    {#each [a, b] as side (side.run_id)}
                        <td>
                            {side.gate_passed === true
                                ? "Passed"
                                : side.gate_passed === false
                                  ? "Failed"
                                  : "Unscored"}{#if side.scores?.errors}<span
                                    class="block text-xs"
                                >
                                    {side.scores.errors} errors
                                </span>{/if}
                        </td>
                    {/each}
                    {#if diff}<td>—</td>{/if}
                </tr>
                <tr>
                    <th scope="row">Run</th><td>
                        {@render record(a, "baseline")}
                    </td><td>
                        {@render record(b, "candidate")}
                    </td>{#if diff}<td>—</td>{/if}
                </tr>
            </tbody>
        </table>
        {#if a.customer_compute || b.customer_compute}
            <div class="space-y-1 text-xs leading-relaxed">
                {#each [a, b] as side, i (side.run_id)}
                    {#if side.customer_compute}
                        <p>
                            <strong>{labels[i]}</strong>
                            · {displayAccount(side.customer_compute)}
                        </p>
                    {/if}
                {/each}
            </div>
        {/if}
        <p class="text-xs leading-relaxed text-muted-foreground">
            Eval only and With startup are estimates. Both count failed attempts
            and exclude training, idle time and cleanup. A dash means
            unavailable.
            {#if a.scores?.serving_charge || b.scores?.serving_charge}
                Recorded cost per correct answer uses only the operator’s charge
                for a dedicated evaluation.
            {/if}
            {#if diff}<span>
                    Changes in accuracy use percentage points.
                </span>{/if}
        </p>
        <details class="text-sm">
            <summary class="cursor-pointer font-medium">
                Evaluation details
            </summary>
            {#each [a, b] as side, i (side.run_id)}
                <div
                    class="mt-2 text-xs leading-relaxed [overflow-wrap:anywhere]"
                >
                    <strong>
                        {labels[i]} · {againstBase && !i
                            ? find(candidate)?.base_model
                            : find(side.run_id)?.name}
                    </strong>
                    <div>
                        {side.metric} · Latency per {side.latency_unit ===
                        "case"
                            ? "case"
                            : "model request"}
                    </div>
                    {#if side.scores?.serving_charge}
                        <div>{chargeDetails(side.scores.serving_charge)}</div>
                    {/if}
                    {#if startupShare(side.scores)}
                        <div>
                            Startup share of test cost · {startupShare(
                                side.scores,
                            )}
                        </div>
                    {/if}
                    <div>Test file · {side.test_sha256 ?? "Unknown"}</div>
                    <div>Grader · {side.grader_sha256 ?? "Unknown"}</div>
                </div>
            {/each}
            <p class="mt-2 text-xs text-muted-foreground">
                These runs store totals. Individual answers aren’t available.
            </p>
        </details>
    {:else if !many && !againstBase && !loading && !listError && choices.length >= 2}
        <p class="text-sm text-muted-foreground">
            Choose two models to check accuracy, latency and cost. Reading saved
            results uses no compute budget.
        </p>
    {/if}
    {#if !many && againstBase && find(candidate) && !pending && !error}
        {#key candidate}
            <Recheck model={find(candidate)!} scored={!!result} />
        {/key}
    {/if}
</div>

<style>
    th,
    td {
        border-bottom: 1px solid var(--border);
        padding: 0.55rem 0.25rem;
    }
    th {
        font-weight: 500;
    }
    th:not(:first-child),
    td {
        text-align: right;
    }
    .cost td span {
        display: none;
    }
    @media (max-width: 480px) {
        .cost td {
            grid-column: 1 / -1;
            display: flex;
            justify-content: space-between;
            gap: 0.5rem;
            padding-block: 0.2rem;
        }
        .cost td span {
            display: inline;
        }
        table {
            font-size: 0.75rem;
        }
        th,
        td {
            padding: 0.4rem 0;
        }
        table,
        thead,
        tbody {
            display: block;
        }
        tr {
            display: grid;
            grid-template-columns: repeat(2, minmax(0, 1fr));
            column-gap: 0.25rem;
            border-bottom: 1px solid var(--border);
        }
        tr:has(:nth-child(4)) {
            grid-template-columns: repeat(3, minmax(0, 1fr));
        }
        th,
        td {
            border: 0;
            text-align: left;
        }
        th:first-child {
            grid-column: 1 / -1;
            padding-bottom: 0;
            color: var(--muted-foreground);
        }
        thead th:first-child {
            position: absolute;
            clip-path: inset(50%);
        }
        th:not(:first-child),
        td {
            text-align: left;
            font-variant-numeric: proportional-nums;
        }
    }
</style>
