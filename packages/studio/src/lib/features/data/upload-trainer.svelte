<script lang="ts">
    import { untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        managedMoney,
        submitManagedRun,
    } from "#lib/features/training/managed.ts";
    import { openManagedRun } from "#lib/features/training/open.ts";
    import AfterEvaluation from "#lib/features/training/after-evaluation.svelte";
    import RecordFields from "./record-fields.svelte";
    import InputColumns from "./input-columns.svelte";
    import RowRepair from "./row-repair.svelte";
    import TrainingVariants from "./training-variants.svelte";
    import DatasetComparison from "./dataset-comparison.svelte";
    import type { ManagedSubmission } from "#lib/features/training/types.ts";
    import type { DataArtifact } from "./types.ts";
    import {
        independent,
        parseUpload,
        cleanUpload,
        extraColumns,
        privateHeader,
        type InputRow,
        practiceOrders,
        practiceFeedback,
        practiceStock,
        projectRows,
        roles,
        suggest,
        type Mapping,
        type ParsedUpload,
    } from "./upload.ts";

    interface Quote {
        request: ManagedSubmission & {
            source: { id: string; kind: string };
            model: string;
            recipe: { method: string; max_steps: number; max_length?: number };
            evaluation: {
                max_tokens?: number;
                min_score: number;
                metric: string;
                max_samples: number;
            };
            serving_seconds: number;
            serving_requests: number;
        };
        reserved: boolean;
        data_origin: string;
        compute_hold_usd: string;
        inference_hold_usd: string;
        idle_seconds?: number;
    }
    let { close }: { close: () => void } = $props();
    const studio = useStudio();
    const epoch = untrack(() => studio.epoch);
    const catalog = $derived(studio.managed.catalog);
    const compatible = (method: string) =>
        catalog?.training_options?.find((o) => o.method === method)?.models ??
        [];
    const labels = {
        prompt: "Primary input",
        answer: "Approved answer",
        group: "Group related rows by",
    };
    let parsed = $state.raw<ParsedUpload | null>(null);
    let mapping = $state<Mapping>({ prompt: "", answer: "", group: "" });
    let excluded = $state.raw<Set<number>>(new Set());
    let extras = $state.raw<string[]>([]);
    let mask = $state(false);
    let showInput = $state(false);
    let editing = $state.raw<InputRow | null>(null);
    let skippedLimit = $state(8);
    let reviewingVariants = $state(false);
    let fileName = $state("");
    let name = $state("");
    let origin = $state<"customer" | "synthetic">("customer");
    let sample = $state(false);
    let approver = $state(untrack(() => studio.session?.email ?? ""));
    let rights = $state("");
    let approved = $state(false);
    let busy = $state(false);
    let problem = $state("");
    let selected = $state("");
    let humanReviewed = $state(false);
    let offset = $state(0);
    let dataset = $state<DataArtifact | null>(null);
    let quote = $state<Quote | null>(null);
    let quick = $state(false);
    let requests = $state<number | undefined>();
    const allowPairs = $derived(
        !catalog?.customer_sft_only || origin === "synthetic",
    );
    const paired = $derived(!!mapping.rejected);
    let choice = $state<"dpo" | "reward" | "sft" | "">("");
    const method = $derived(
        choice ||
            (paired ? (compatible("dpo").length ? "dpo" : "reward") : "sft"),
    );
    const models = $derived(compatible(method));
    const methodLabel = {
        sft: "Supervised LoRA",
        dpo: "Preference LoRA · DPO",
        reward: "Reward model · RLHF step 1",
    };
    const compactModel = "qwen3-06b";
    const canUseQuick = $derived(
        method === "sft" &&
            catalog?.short_answers &&
            models.includes(compactModel) &&
            dataset &&
            (dataset.metric ?? "exact_match") === "exact_match",
    );
    const compact = $derived(!!canUseQuick && quick);
    const model = $derived(
        compact
            ? compactModel
            : selected ||
                  (method === "sft" && catalog?.session_defaults?.sft_model) ||
                  models[0] ||
                  "",
    );
    const review = $derived(
        parsed && cleanUpload(parsed, mapping, excluded, { extras, mask }),
    );
    const usedColumns = $derived([
        mapping.prompt,
        ...extras,
        mapping.answer,
        ...(mapping.rejected ? [mapping.rejected] : []),
        ...(mapping.group === independent ? [] : [mapping.group]),
    ]);
    function resetFields() {
        mask = false;
        showInput = false;
        editing = null;
        extras = [];
        excluded = new Set();
        invalidate();
    }
    function editRow(n: number) {
        if (!parsed || busy) return;
        editing = parsed.inputs.find((r) => r.row === n) ?? null;
        approved = false;
    }
    function applyEdit(patch: Record<string, string>) {
        if (!parsed || !editing || busy) return;
        const row = editing.row;
        parsed = {
            ...parsed,
            inputs: parsed.inputs.map((r) =>
                r.row === row ? { row, data: { ...r.data, ...patch } } : r,
            ),
        };
        editing = null;
        invalidate();
        const issue = review?.skipped.find((r) => r.row === row);
        if (issue)
            problem =
                "Row " + row + " is still excluded. " + issue.reason + ".";
        else {
            const idx = review?.rows.findIndex((r) => r.row === row) ?? 0;
            offset = Math.floor(Math.max(0, idx) / pageSize) * pageSize;
        }
    }
    async function useVariants(updated: DataArtifact) {
        if (
            studio.epoch !== epoch ||
            blocked ||
            permission ||
            updated.project !== catalog?.project
        )
            return;
        dataset = updated;
        quote = null;
        reviewingVariants = false;
        busy = true;
        try {
            await studio.refresh();
            if (studio.epoch === epoch) await prepare();
        } catch (err) {
            problem = message(err);
        } finally {
            busy = false;
        }
    }
    const permission = $derived(
        !!(parsed || dataset) &&
            origin === "customer" &&
            catalog?.synthetic_only,
    );
    const blocked = $derived(
        !studio.connected ||
            studio.epoch !== epoch ||
            !!studio.managed.error ||
            !catalog?.available ||
            catalog.execution !== "aws-sagemaker" ||
            !catalog.project ||
            (paired && !allowPairs) ||
            !models.includes(model),
    );
    const validName = $derived(
        name.length <= 20 && /^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$/.test(name),
    );
    const canSave = $derived(
        !!review &&
            !editing &&
            review.groups >= 3 &&
            !!rights.trim() &&
            !!approver.trim() &&
            approved &&
            !permission &&
            !blocked &&
            !busy,
    );
    const pageSize = 6;
    function invalidate() {
        approved = false;
        problem = "";
        offset = 0;
        skippedLimit = 8;
    }
    function load(content: string, file: string, practice = false) {
        parsed = null;
        resetFields();
        sample = practice;
        humanReviewed = false;
        quick = practice && file === "orders.csv";
        requests = undefined;
        selected = "";
        choice = "";
        name = practice
            ? quick
                ? "order-review"
                : "ticket-routing"
            : "company-examples";
        origin = practice ? "synthetic" : "customer";
        rights = practice ? "Faraday synthetic practice file" : "";
        approver =
            studio.session?.email || (practice ? "practice-reviewer" : "");
        try {
            const next = parseUpload(content, file);
            mapping = suggest(next.columns);
            if (practice && file === "stock.csv") {
                name = "stock-decisions";
                mapping.prompt = "Item";
                extras = ["Available", "Requested"];
            }
            if (
                !allowPairs ||
                !(compatible("dpo").length || compatible("reward").length)
            )
                mapping.rejected = "";
            fileName = file;
            parsed = next;
        } catch (err) {
            problem = message(err);
        }
    }
    function message(err: unknown) {
        return err instanceof Error
            ? err.message
            : "Check the workspace connection and try again.";
    }
    async function pick(e: Event & { currentTarget: HTMLInputElement }) {
        const file = e.currentTarget.files?.[0];
        if (!file) return;
        busy = true;
        try {
            if (file.size > 1048576) throw new Error("Use a file up to 1 MiB.");
            load(await file.text(), file.name);
        } catch (err) {
            problem = message(err);
        } finally {
            busy = false;
        }
    }
    function remove(row: number) {
        excluded = new Set([...excluded, row]);
        approved = false;
        problem = "";
        if (review && offset >= review.rows.length)
            offset = Math.max(0, offset - pageSize);
    }
    async function save() {
        if (!canSave || !review || dataset || !catalog) return;
        problem = "";
        busy = true;
        const project = catalog.project;
        try {
            const rows = await projectRows(review.rows);
            if (
                blocked ||
                permission ||
                catalog.project !== project ||
                epoch !== studio.epoch
            )
                return;
            const result = await studio.post<{ dataset: DataArtifact }>(
                "/v1/data/reviewed-uploads",
                {
                    name: name.trim(),
                    project,
                    evidence_kind: origin,
                    approved_by: approver.trim(),
                    principals: [approver.trim()],
                    rights_ref: rights.trim(),
                    approved_for_training_and_evaluation: approved,
                    rows,
                },
            );
            if (studio.epoch !== epoch) return;
            const d = result.dataset;
            if (
                !d?.id ||
                d.kind !== "datasets" ||
                d.evidence_kind !== origin ||
                d.project !== project ||
                !d.counts ||
                !d.counts.train ||
                !d.counts.dev ||
                !d.counts.test
            )
                throw new Error(
                    "Check Data for the saved dataset before trying again.",
                );
            dataset = d;
            parsed = null;
            studio.dataTab = "datasets";
            await studio.refresh();
            if (epoch === studio.epoch) await prepare();
        } catch (err) {
            problem = message(err);
        } finally {
            busy = false;
        }
    }
    async function prepare() {
        if (
            !dataset ||
            blocked ||
            permission ||
            studio.managed.pending ||
            (method === "reward" && origin === "customer" && !humanReviewed) ||
            dataset.project !== catalog?.project
        )
            return;
        busy = true;
        problem = "";
        quote = null;
        const id = crypto.randomUUID();
        const useQuick = compact;
        try {
            const result = await studio.post<Quote>(
                "/v1/managed-runs/prepare",
                {
                    id,
                    name: dataset.name,
                    dataset: dataset.id,
                    method,
                    ...(method === "reward"
                        ? {
                              feedback_origin:
                                  origin === "synthetic"
                                      ? "synthetic"
                                      : "human",
                              feedback_ref: rights.trim(),
                          }
                        : {}),
                    model,
                    metric: dataset.metric ?? "exact_match",
                    lora_rank: 16,
                    ...(method !== "reward" && requests !== undefined
                        ? { serving_requests: requests }
                        : {}),
                    ...(useQuick ? { short_answers: true, max_steps: 64 } : {}),
                },
            );
            if (epoch !== studio.epoch) return;
            const req = result?.request;
            if (
                result?.reserved !== false ||
                result.data_origin !== origin ||
                req?.id !== id ||
                req.source.id !== dataset.id ||
                req.source.kind !== "datasets" ||
                req.model !== model ||
                (method !== "reward" &&
                    requests !== undefined &&
                    req.serving_requests !== requests) ||
                useQuick !== compact ||
                (useQuick &&
                    (req.recipe.max_steps !== 64 ||
                        req.recipe.max_length !== 512 ||
                        req.evaluation.max_tokens !== 32 ||
                        req.evaluation.min_score !== 1)) ||
                req.recipe.method !== method ||
                req.evaluation.metric !== (dataset.metric ?? "exact_match")
            )
                throw new Error("Settings changed. Review this run again.");
            quote = result;
        } catch (err) {
            problem = message(err);
        } finally {
            busy = false;
        }
    }
    async function start() {
        if (
            !quote ||
            reviewingVariants ||
            quote.request.source.id !== dataset?.id ||
            busy ||
            blocked ||
            permission ||
            studio.managed.pending ||
            dataset?.project !== catalog?.project ||
            quote.request.recipe.method !== method ||
            quote.request.model !== model
        )
            return;
        busy = true;
        problem = "";
        try {
            const run = await submitManagedRun(studio, quote.request);
            quote = null;
            if (epoch !== studio.epoch) return;
            if (run) {
                close();
                openManagedRun(studio, run);
            } else
                problem =
                    "Check the last submission in Training before trying again.";
        } catch (err) {
            problem = message(err);
        } finally {
            busy = false;
        }
    }
</script>

<section
    class="rounded-xl border bg-card p-5 shadow-xs"
    aria-label="Upload and train"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
            <p class="text-xs font-medium text-muted-foreground">
                {dataset
                    ? reviewingVariants
                        ? "3 of 3 · Training data"
                        : "3 of 3 · Review cost"
                    : parsed
                      ? "2 of 3 · Check your examples"
                      : "1 of 3 · Choose a file"}
            </p>
            <h2 class="mt-1 text-lg font-semibold">
                {dataset
                    ? reviewingVariants
                        ? "Review synthetic examples"
                        : "Review training on AWS"
                    : parsed
                      ? "Check your examples"
                      : "Train on your own examples"}
            </h2>
        </div>
        <Button variant="ghost" size="sm" disabled={busy} onclick={close}>
            Close
        </Button>
    </div>
    {#if !parsed && !dataset}
        <p class="mt-1 text-sm text-muted-foreground">
            Map an input to an approved answer. Add a rejected answer to learn
            from corrections. Unused columns stay in your browser.
        </p>
        <div
            class="mt-4 flex flex-wrap items-center gap-3 rounded-lg border border-dashed bg-muted/30 p-4"
        >
            <div class="min-w-0 flex-1 basis-64">
                <label
                    class="mb-2 block text-sm font-medium"
                    for="training-export"
                >
                    CSV, TSV, JSON or JSONL · 1 MiB · 1,000 rows
                </label>
                <Input
                    id="training-export"
                    type="file"
                    accept=".csv,.tsv,.json,.jsonl,.ndjson"
                    onchange={pick}
                    disabled={busy}
                />
            </div>
            <Button
                variant="outline"
                disabled={busy}
                onclick={() => load(practiceOrders(), "orders.csv", true)}
            >
                Try a messy sample
            </Button>
            <Button
                variant="outline"
                disabled={busy}
                onclick={() => load(practiceStock(), "stock.csv", true)}
            >
                Try stock decisions
            </Button>
            {#if compatible("dpo").length || compatible("reward").length}
                <Button
                    variant="outline"
                    disabled={busy}
                    onclick={() =>
                        load(practiceFeedback(), "routing.json", true)}
                >
                    Try feedback pairs
                </Button>
            {/if}
        </div>
    {:else if parsed}
        <div class="mt-3 flex flex-wrap items-center gap-3 text-sm">
            <strong class="max-w-full truncate">{fileName}</strong><span>
                {parsed.inputs.length} rows · {sample
                    ? "Synthetic practice"
                    : "Company data"}
            </span>
            <Button
                variant="link"
                size="sm"
                disabled={busy}
                onclick={() => {
                    parsed = null;
                    resetFields();
                }}
            >
                Change file
            </Button>
        </div>
        <fieldset
            disabled={busy}
            class="mt-4 grid min-w-0 gap-3 sm:grid-cols-3"
        >
            {#each roles as role (role)}
                <label class="min-w-0 text-sm font-medium">
                    {labels[role]}
                    <select
                        class="mt-1 block h-9 w-full rounded-md border bg-background px-2 text-sm font-normal"
                        value={mapping[role]}
                        onchange={(e) => {
                            mapping[role] = e.currentTarget.value;
                            resetFields();
                        }}
                    >
                        <option value="">Select column</option>
                        {#if role === "group"}<option value={independent}>
                                Each question is independent
                            </option>{/if}
                        {#each parsed.columns as column (column)}<option
                                value={column}
                                disabled={privateHeader(column)}
                            >
                                {column}
                            </option>{/each}
                    </select>
                </label>
            {/each}
        </fieldset>
        {#if allowPairs && (compatible("dpo").length || compatible("reward").length)}
            <label class="mt-3 block text-sm font-medium">
                Rejected answer · optional
                <select
                    class="mt-1 block h-9 w-full rounded-md border bg-background px-2 text-sm font-normal"
                    disabled={busy}
                    value={mapping.rejected ?? ""}
                    onchange={(e) => {
                        mapping.rejected = e.currentTarget.value;
                        selected = "";
                        choice = "";
                        resetFields();
                    }}
                >
                    <option value="">Use approved answers only</option>
                    {#each parsed.columns as col (col)}<option
                            value={col}
                            disabled={privateHeader(col)}
                        >
                            {col}
                        </option>{/each}
                </select>
            </label>
        {:else if catalog?.customer_sft_only && origin === "customer"}
            <p class="mt-2 text-sm text-muted-foreground">
                This workspace permits supervised training only for company
                data. Rejected answers stay local.
            </p>
        {/if}
        <InputColumns
            available={extraColumns(parsed, mapping)}
            selected={extras}
            disabled={busy || !!editing}
            change={(values) => {
                extras = values;
                invalidate();
            }}
        />
        {#if !review}<p class="mt-3 text-sm">
                Use one ID per order, ticket or case. If each question stands
                alone, select “Each question is independent”.
            </p>
        {:else}
            <div
                class="mt-4 flex flex-wrap items-baseline gap-x-4 gap-y-1 text-sm"
            >
                {#if extras.length}
                    <Button
                        size="sm"
                        variant="link"
                        onclick={() => (showInput = !showInput)}
                    >
                        {showInput ? "Show fields" : "Show JSON"}
                    </Button>
                {/if}
                <strong>{review.rows.length} ready</strong><span>
                    {review.groups} groups
                </span><span>{review.skipped.length} excluded</span>
                <span class="text-muted-foreground">
                    {parsed.columns.length - usedColumns.length} unused columns stay
                    local
                </span>
            </div>
            <p class="mt-1 text-xs text-muted-foreground">
                Group IDs are hashed. Check the preview for private details
                before saving.
            </p>
            {#if review.contacts}
                <div class="mt-2 flex flex-wrap items-center gap-2 text-sm">
                    <Button
                        variant="outline"
                        size="sm"
                        aria-pressed={mask}
                        disabled={busy || !!editing}
                        onclick={() => {
                            mask = !mask;
                            invalidate();
                        }}
                    >
                        {mask ? "Undo contact masking" : "Mask contact details"}
                    </Button>
                    <span class="text-xs text-muted-foreground">
                        {mask
                            ? review.masked + " ready with masked inputs"
                            : "Emails or phone numbers in " +
                              review.contacts +
                              " input rows"}. Answers stay unchanged.
                    </span>
                </div>
            {/if}
            {#if review.skipped.length}
                <details class="mt-2 text-sm">
                    <summary class="cursor-pointer font-medium">
                        Why rows were excluded
                    </summary>
                    <ul class="mt-2 max-h-60 divide-y overflow-auto">
                        {#each review.skipped.slice(0, skippedLimit) as r (r.row)}
                            <li
                                class="flex min-h-9 items-center justify-between gap-2"
                            >
                                <span>Row {r.row} · {r.reason}</span>
                                {#if !["Excluded by you", "Duplicate question", "Malformed record"].includes(r.reason)}
                                    <Button
                                        size="sm"
                                        variant="link"
                                        aria-label={"Fix row " + r.row}
                                        disabled={busy || !!editing}
                                        onclick={() => editRow(r.row)}
                                    >
                                        Fix
                                    </Button>
                                {/if}
                            </li>
                        {/each}
                    </ul>
                    {#if skippedLimit < review.skipped.length}
                        <Button
                            size="sm"
                            variant="link"
                            onclick={() => (skippedLimit += 25)}
                        >
                            Show more excluded rows
                        </Button>
                    {/if}
                </details>
            {/if}
            {#if editing}
                <RowRepair
                    row={editing}
                    columns={usedColumns}
                    apply={applyEdit}
                    cancel={() => (editing = null)}
                />
            {/if}
            {#if review.rows.length}
                <div class="mt-3 overflow-auto rounded-lg border">
                    <table class="w-full text-left text-sm">
                        <thead class="bg-muted/60">
                            <tr>
                                <th class="p-2">Row</th><th>
                                    {extras.length ? "Model input" : "Question"}
                                </th><th> Approved </th>{#if paired}<th>
                                        Rejected
                                    </th>{/if}<th>
                                    <span class="sr-only">Action</span>
                                </th>
                            </tr>
                        </thead>
                        <tbody>
                            {#each review.rows.slice(offset, offset + pageSize) as r (r.row)}
                                <tr class="border-t">
                                    <td class="p-2 text-muted-foreground">
                                        {r.row}
                                    </td><td
                                        class="max-w-80 py-2 pr-3 wrap-anywhere whitespace-pre-wrap"
                                    >
                                        {#if extras.length && !showInput}
                                            <RecordFields input={r.prompt} />
                                        {:else}
                                            {r.prompt}
                                        {/if}
                                    </td><td
                                        class="max-w-52 py-2 pr-3 wrap-anywhere whitespace-pre-wrap"
                                    >
                                        {r.answer}
                                    </td>{#if paired}<td
                                            class="max-w-52 py-2 pr-3 wrap-anywhere whitespace-pre-wrap"
                                        >
                                            {r.rejected}
                                        </td>{/if}<td class="text-right">
                                        <Button
                                            variant="ghost"
                                            size="sm"
                                            aria-label={"Edit row " + r.row}
                                            disabled={busy || !!editing}
                                            onclick={() => editRow(r.row)}
                                        >
                                            Edit
                                        </Button>
                                        <Button
                                            variant="ghost"
                                            size="sm"
                                            aria-label={"Exclude row " + r.row}
                                            disabled={busy || !!editing}
                                            onclick={() => remove(r.row)}
                                        >
                                            Exclude
                                        </Button>
                                    </td>
                                </tr>
                            {/each}
                        </tbody>
                    </table>
                </div>
            {/if}
            <div class="flex flex-wrap items-center gap-2 pt-1 text-xs">
                {#if excluded.size}<Button
                        size="sm"
                        variant="link"
                        disabled={busy}
                        onclick={() => {
                            excluded = new Set();
                            invalidate();
                        }}
                    >
                        Undo exclusions
                    </Button>{/if}
                {#if review.rows.length > pageSize}<span class="ml-auto">
                        {offset + 1}–{Math.min(
                            offset + pageSize,
                            review.rows.length,
                        )} of {review.rows.length}
                    </span>
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={!offset}
                        onclick={() => (offset -= pageSize)}
                    >
                        Previous
                    </Button><Button
                        variant="outline"
                        size="sm"
                        disabled={offset + pageSize >= review.rows.length}
                        onclick={() => (offset += pageSize)}
                    >
                        Next
                    </Button>{/if}
            </div>
            {#if review.groups < 3}<p class="my-3 text-sm">
                    Add at least three independent groups to separate training,
                    development and test examples.
                </p>{/if}
            <fieldset
                class="mt-4 grid min-w-0 gap-3 sm:grid-cols-3"
                disabled={busy}
            >
                <label class="text-sm">
                    Dataset name<Input
                        class="mt-1"
                        bind:value={name}
                        maxlength={20}
                        oninput={() => (approved = false)}
                    />
                </label>
                <label class="text-sm">
                    Reviewer<Input
                        class="mt-1"
                        bind:value={approver}
                        placeholder="Name or work email"
                        maxlength={160}
                        oninput={() => (approved = false)}
                    />
                </label>
                <label class="text-sm">
                    Approval reference<Input
                        class="mt-1"
                        bind:value={rights}
                        maxlength={300}
                        placeholder="Policy or ticket"
                        oninput={() => (approved = false)}
                    />
                </label>
            </fieldset>
            <label class="mt-4 flex items-start gap-2 text-sm">
                <input
                    class="mt-1"
                    type="checkbox"
                    bind:checked={approved}
                    disabled={busy || permission || blocked || !!editing}
                />
                I reviewed the retained rows and approve storage in this workspace,
                training and evaluation in {catalog?.project ?? "this project"}.
                Workspace operators can see the saved examples.
            </label>
            <div class="mt-4 flex flex-wrap items-center gap-3">
                <Button disabled={!canSave || !validName} onclick={save}>
                    {busy ? "Preparing…" : "Save dataset and review cost"}
                </Button>
                <span class="text-sm text-muted-foreground">
                    {validName
                        ? "No GPU starts yet."
                        : "Start with a lowercase letter. Use up to 20 letters, digits and single hyphens."}
                </span>
            </div>
        {/if}
    {:else if dataset}
        <p class="mt-2 text-sm">
            {dataset.name} · {dataset.counts?.train} training · {dataset.counts
                ?.dev} development · {dataset.counts?.test} test
        </p>
        {#if dataset.training_variants}
            <p class="mt-1 text-xs text-muted-foreground">
                {dataset.training_variants.added} synthetic training examples added.
                Development and test sets are unchanged.
            </p>
        {:else if !paired}
            <TrainingVariants
                source={dataset}
                reviewer={approver.trim()}
                initial={sample && fileName === "stock.csv"
                    ? "boundary-v1"
                    : "format-v1"}
                disabled={blocked ||
                    busy ||
                    permission ||
                    !!studio.managed.pending}
                bind:reviewing={reviewingVariants}
                useDataset={useVariants}
            />
        {/if}
        {#if !reviewingVariants}
            {#if paired}
                <label class="mt-4 block max-w-md text-sm">
                    Training method
                    <select
                        class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                        value={method}
                        disabled={busy}
                        onchange={(e) => {
                            choice = e.currentTarget.value as
                                "dpo" | "reward" | "sft";
                            selected = "";
                            quote = null;
                            void prepare();
                        }}
                    >
                        {#if compatible("dpo").length}<option value="dpo">
                                Learn from pairs · DPO
                            </option>{/if}
                        {#if compatible("reward").length}<option value="reward">
                                Train a reward model · RLHF
                            </option>{/if}
                        {#if compatible("sft").length}<option value="sft">
                                Use approved answers only · SFT
                            </option>{/if}
                    </select>
                </label>
            {/if}
            {#if method === "reward" && origin === "customer"}
                <label class="mt-3 flex items-start gap-2 text-sm">
                    <input
                        type="checkbox"
                        class="mt-1"
                        disabled={busy}
                        checked={humanReviewed}
                        onchange={(e) => {
                            quote = null;
                            humanReviewed = e.currentTarget.checked;
                            if (humanReviewed) void prepare();
                        }}
                    />
                    A human reviewed each preference under the recorded approval.
                </label>
            {/if}
            {#if canUseQuick}
                <label class="mt-4 flex items-start gap-2 text-sm">
                    <input
                        type="checkbox"
                        class="mt-1 accent-primary"
                        aria-label="Short answers"
                        checked={compact}
                        disabled={busy}
                        onchange={(event) => {
                            quick = event.currentTarget.checked;
                            quote = null;
                            void prepare();
                        }}
                    />
                    <span>
                        <strong>Short answers · Qwen3 0.6B</strong>
                        <span class="block text-muted-foreground">
                            For labels and short replies. Up to 512 tokens per
                            training example, 32 per reply. Every test must
                            pass.
                        </span>
                    </span>
                </label>
            {/if}
            <label class="mt-4 block max-w-md text-sm">
                Base model<select
                    class="mt-1 block h-9 w-full rounded-md border bg-background px-2"
                    value={model}
                    disabled={busy || compact}
                    onchange={(e) => {
                        selected = e.currentTarget.value;
                        quote = null;
                        problem = "";
                    }}
                >
                    {#each models as m (m)}<option value={m}>{m}</option>{/each}
                </select>
            </label>
            {#if method !== "reward" && catalog?.save_after_evaluation}
                <AfterEvaluation
                    {requests}
                    disabled={busy}
                    change={(n) => {
                        requests = n;
                        quote = null;
                        void prepare();
                    }}
                />
            {/if}
            {#if quote}
                <div
                    class="mt-4 grid gap-3 rounded-lg border bg-muted/30 p-4 text-sm sm:grid-cols-2"
                >
                    <div>
                        <strong>
                            {methodLabel[method]} · {quote.request.recipe
                                .max_steps} steps
                        </strong>
                        {#if method === "reward"}
                            <p>
                                Scores answer pairs. Review the separate GRPO
                                run after the reward model is ready.
                            </p>
                        {:else if quote.request.serving_requests === 0}
                            <p>
                                Run the held-out tests and shut down the GPU.
                                Start inference later from Models if the model
                                passes.
                            </p>
                        {:else}
                            <p>
                                {dataset.metric === "json_match"
                                    ? "JSON comparison"
                                    : "Exact answers"} on up to {Math.min(
                                    dataset.counts?.test ?? 0,
                                    quote.request.evaluation.max_samples,
                                )} unseen examples. Inference starts only at {Math.round(
                                    quote.request.evaluation.min_score * 100,
                                )}% or better.
                            </p>
                        {/if}
                    </div>
                    <div>
                        <strong>Budget hold</strong>
                        <p>
                            {managedMoney(quote.compute_hold_usd)} compute{#if method !== "reward" && quote.request.serving_requests}
                                + {managedMoney(quote.inference_hold_usd)} for {quote
                                    .request.serving_requests} requests.{/if}
                        </p>
                        {#if method !== "reward" && !quote.request.serving_requests}
                            <p>
                                No inference hold. Startup, evaluation and
                                cleanup are included.
                            </p>
                        {:else if method !== "reward"}
                            <p>
                                Stops after {quote.request.serving_seconds / 60} minutes{quote.idle_seconds
                                    ? " or " +
                                      quote.idle_seconds / 60 +
                                      " minutes idle"
                                    : ""}.
                            </p>
                        {/if}
                    </div>
                </div>
                <Button
                    class="mt-4"
                    disabled={blocked ||
                        reviewingVariants ||
                        busy ||
                        permission ||
                        !!studio.managed.pending}
                    onclick={start}
                >
                    {busy ? "Submitting…" : "Start training on AWS"}
                </Button>
            {:else}
                <Button
                    class="mt-3"
                    disabled={blocked ||
                        busy ||
                        (method === "reward" &&
                            origin === "customer" &&
                            !humanReviewed) ||
                        !!studio.managed.pending ||
                        permission}
                    onclick={prepare}
                >
                    {busy ? "Checking budget…" : "Review run"}
                </Button>
            {/if}
            <DatasetComparison dataset={dataset.id} disabled={busy} />
        {/if}
        {#if studio.managed.pending}<p class="mt-2 text-sm">
                Check your last submission in Training first.
            </p>{/if}
    {/if}
    {#if permission}<p class="mt-3 text-sm" role="status">
            This workspace is limited to synthetic examples. Your company file
            stays in your browser.
        </p>
    {:else if blocked}<p class="mt-3 text-sm" role="status">
            Connect an AWS workspace with supervised training to save and train.
        </p>{/if}
    {#if problem}<p class="mt-3 text-sm text-destructive" role="alert">
            {problem}
        </p>{/if}
</section>
