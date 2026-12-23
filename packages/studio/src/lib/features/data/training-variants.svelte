<script lang="ts">
    import { SvelteSet } from "svelte/reactivity";
    import { onDestroy, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import FollowUps from "./follow-ups.svelte";
    import RecordFields from "./record-fields.svelte";
    import type { DataArtifact } from "./types.ts";

    type Recipe =
        "format-v1" | "reference-v1" | "boundary-v1" | "reservation-v1";
    type Preview = {
        focus?: "rare_answer" | "decision_boundary" | "none";
        dataset: string;
        recipe: Recipe;
        max_additions: number;
        training_rows: number;
        rule?: {
            left: string;
            right: string;
            inclusive: boolean;
            below: string;
            above: string;
        };
        variants: {
            id: string;
            source_row: number;
            original: string;
            original_answer: string;
            prompt: string;
            answer: string;
        }[];
    };
    let {
        source,
        reviewer,
        autoPreview = false,
        disabled,
        reviewing = $bindable(),
        allowDrafts = false,
        useDataset,
    }: {
        source: DataArtifact;
        reviewer: string;
        autoPreview?: boolean;
        disabled: boolean;
        reviewing: boolean;
        allowDrafts?: boolean;
        useDataset: (dataset: DataArtifact) => Promise<void>;
    } = $props();
    const studio = useStudio();
    $effect(() => {
        if (reviewing) return untrack(() => studio.trackForm());
    });
    const pageSize = 4;
    let followUps = $state(false);
    let pending = $state(false);
    let showInput = $state(false);
    let error = $state("");
    let limit = $state<number | undefined>();
    let recipe = $state<Recipe>("format-v1");
    let preview = $state.raw<Preview | null>(null);
    const selected = new SvelteSet<string>();
    let offset = $state(0);
    const page = $derived(
        preview?.variants.slice(offset, offset + pageSize) ?? [],
    );
    // Collapse repetition only if the exact proposed JSON is reproducible from the original.
    const wrapped = $derived(
        preview?.recipe === "format-v1" &&
            page.length > 0 &&
            page.every(
                (v) =>
                    typeof v.original === "string" &&
                    v.prompt === JSON.stringify({ request: v.original }),
            ),
    );
    const sharedLine = $derived.by(() => {
        if (!wrapped || page.length < 2) return "";
        const first = page[0].original;
        const line = first.slice(0, first.indexOf("\n") + 1);
        return line.trim() &&
            page.every(
                (v) =>
                    v.original.startsWith(line) &&
                    v.original.slice(line.length).trim(),
            )
            ? line
            : "";
    });
    const capacity = $derived(preview?.max_additions ?? 0);
    const api = $derived(
        "/v1/data/datasets/" + source.id + "/training-variants",
    );
    const profile = $derived(studio.managed.catalog?.compute?.profile_sha256);
    let previewProfile: string | undefined;
    function post<T>(path: string, body: unknown) {
        return studio.api<T>(path, {
            method: "POST",
            headers: previewProfile
                ? { "X-Faraday-Profile-SHA256": previewProfile }
                : undefined,
            body: JSON.stringify(body),
        });
    }
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    function toggle(id: string) {
        if (selected.has(id)) selected.delete(id);
        else if (selected.size < capacity) selected.add(id);
    }
    let checkedGaps = $state(false);
    let noGaps = $state(false);
    $effect(() => {
        if (
            autoPreview &&
            !disabled &&
            !checkedGaps &&
            !reviewing &&
            !pending
        ) {
            checkedGaps = true;
            limit = 10;
            untrack(() => void review("gaps"));
        }
    });
    async function review(next: Recipe | "auto" | "gaps") {
        if (disabled || pending || !studio.requireConnection()) return;
        const epoch = studio.epoch,
            dataset = source.id;
        pending = reviewing = true;
        if (next !== "auto" && next !== "gaps") recipe = next;
        noGaps = false;
        preview = null;
        selected.clear();
        offset = 0;
        error = "";
        try {
            previewProfile = profile;
            const result = await post<Preview>(api + "/preview", {
                recipe: next,
                ...(limit === undefined ? {} : { limit }),
            });
            if (
                !alive ||
                epoch !== studio.epoch ||
                dataset !== source.id ||
                !studio.connected
            )
                return;
            if (
                previewProfile !== profile ||
                result.dataset !== dataset ||
                (next !== "auto" &&
                    next !== "gaps" &&
                    result.recipe !== next) ||
                (next === "gaps" &&
                    (!result.focus ||
                        (result.focus === "none") !==
                            (result.variants?.length === 0) ||
                        result.recipe === "reference-v1")) ||
                ![
                    "reservation-v1",
                    "boundary-v1",
                    "reference-v1",
                    "format-v1",
                ].includes(result.recipe) ||
                result.training_rows !== source.counts?.train ||
                !Array.isArray(result.variants) ||
                result.max_additions < 0 ||
                (limit !== undefined && result.variants.length > limit) ||
                result.variants.length > result.training_rows
            )
                throw new Error("Check the source dataset and preview again.");
            if (next === "gaps" && result.focus === "none") {
                reviewing = false;
                noGaps = true;
                limit = undefined;
                return;
            }
            showInput = false;
            recipe = result.recipe;
            preview = result;
        } catch (e) {
            if (next === "gaps" && alive) reviewing = false;
            if (alive && epoch === studio.epoch)
                error =
                    e instanceof Error
                        ? e.message
                        : "Could not preview examples.";
        } finally {
            pending = false;
        }
    }
    async function save() {
        if (
            !preview ||
            disabled ||
            pending ||
            !selected.size ||
            !studio.requireConnection()
        )
            return;
        const epoch = studio.epoch,
            dataset = source.id;
        pending = true;
        error = "";
        try {
            if (previewProfile !== profile || preview.dataset !== dataset)
                throw new Error(
                    "The dataset or compute changed. Preview the examples again.",
                );
            const { dataset: d } = await post<{ dataset: DataArtifact }>(api, {
                recipe,
                ...(limit === undefined ? {} : { limit }),
                selected: [...selected],
                approved_by: reviewer,
                approved_for_training: true,
            });
            if (
                !alive ||
                epoch !== studio.epoch ||
                dataset !== source.id ||
                !studio.connected
            )
                return;
            if (
                previewProfile !== profile ||
                !d?.id ||
                d.id === dataset ||
                d.kind !== "datasets" ||
                d.project !== source.project ||
                d.evidence_kind !== source.evidence_kind ||
                d.training_variants?.source_dataset !== dataset ||
                d.training_variants.recipe !== recipe ||
                d.training_variants.added !== selected.size ||
                d.counts?.train !== preview.training_rows + selected.size ||
                d.counts.dev !== source.counts?.dev ||
                d.counts.test !== source.counts?.test ||
                d.files?.["dev.eval.jsonl"] !==
                    source.files?.["dev.eval.jsonl"] ||
                d.files?.["test.eval.jsonl"] !==
                    source.files?.["test.eval.jsonl"]
            )
                throw new Error(
                    "Check the saved dataset before starting training.",
                );
            await useDataset(d);
        } catch (e) {
            if (alive && epoch === studio.epoch)
                error =
                    e instanceof Error
                        ? e.message
                        : "Could not save the examples.";
        } finally {
            pending = false;
        }
    }
</script>

{#if followUps}
    <FollowUps
        {source}
        {reviewer}
        {disabled}
        {allowDrafts}
        {useDataset}
        close={() => {
            followUps = false;
            reviewing = false;
        }}
    />
{/if}
<div hidden={followUps} class="mt-4 min-w-0 rounded-lg border p-3 text-sm">
    <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
            {#if !reviewing}<h3 class="font-medium">
                    Synthetic examples <span
                        class="font-normal text-muted-foreground"
                    >
                        · Optional
                    </span>
                </h3>{/if}
            <p class="mt-0.5 text-xs text-muted-foreground">
                {noGaps
                    ? "No supported gaps found in training. "
                    : preview?.focus === "rare_answer"
                      ? "New formats for rare answers. "
                      : preview?.focus === "decision_boundary"
                        ? "New cases on the other side of a decision. "
                        : "Suggest cases from training rows. "}Development and
                test sets stay fixed.
            </p>
        </div>
        {#if !reviewing}
            <label class="flex items-center gap-2 text-xs">
                Max new examples
                <input
                    class="h-8 w-24 rounded-md border bg-background px-2"
                    type="number"
                    min="1"
                    max="1000"
                    step="1"
                    placeholder="All"
                    {disabled}
                    bind:value={limit}
                />
            </label>
            <Button
                size="sm"
                variant="outline"
                disabled={disabled ||
                    (limit !== undefined &&
                        (!Number.isInteger(limit) ||
                            limit < 1 ||
                            limit > 1000))}
                onclick={() => review("auto")}
            >
                Preview examples
            </Button>
            {#if source.follow_ups_available && source.reviewed_upload && source.metric === "exact_match" && source.counts?.train && (source.evidence_kind === "customer" || source.evidence_kind === "synthetic")}
                <Button
                    size="sm"
                    variant="outline"
                    {disabled}
                    onclick={() => {
                        reviewing = true;
                        followUps = true;
                    }}
                >
                    Add follow-ups
                </Button>
            {/if}
        {:else}
            <Button
                size="sm"
                variant="ghost"
                disabled={pending}
                onclick={() => {
                    reviewing = false;
                    preview = null;
                    selected.clear();
                    error = "";
                }}
            >
                Keep original dataset
            </Button>
        {/if}
    </div>
    {#if !reviewing && error}
        <p class="mt-2 text-destructive" role="alert">
            Couldn’t check for gaps. The saved dataset is unchanged.
        </p>
    {/if}
    {#if reviewing && !followUps}
        <div class="mt-3 flex flex-wrap items-center gap-2">
            <label class="flex flex-wrap items-center gap-2">
                Change
                <select
                    class="h-9 max-w-full rounded-md border bg-background px-2"
                    value={recipe}
                    disabled={pending || disabled}
                    onchange={(e) => review(e.currentTarget.value as Recipe)}
                >
                    <option value="format-v1">Input format</option>
                    <option value="reference-v1">Reference numbers</option>
                    <option value="boundary-v1">Decision boundaries</option>
                    <option value="reservation-v1">
                        Stock after reservations
                    </option>
                </select>
            </label>
            <span class="text-xs text-muted-foreground">
                {recipe === "format-v1"
                    ? "Switch between text and structured records."
                    : recipe === "reference-v1"
                      ? "Order IDs need #, No. or ID. Check that the number has no effect on the answer."
                      : recipe === "reservation-v1"
                        ? "Change only Reserved. Leave exactly enough stock or one unit too few."
                        : "Check where a change in quantity would flip the decision."}
            </span>
        </div>
        {#if error}<p class="mt-2 text-destructive" role="alert">
                {error}
            </p>{/if}
        {#if !preview && pending}
            <p class="mt-2" role="status">Checking training rows…</p>
        {:else if preview && !capacity}
            <p class="mt-2">This dataset is at the 1,000-example limit.</p>
        {:else if preview && !page.length}
            <p class="mt-2">
                {recipe === "boundary-v1"
                    ? "No clear comparison between two numeric inputs. We need examples on both sides and at equality."
                    : recipe === "reservation-v1"
                      ? "No new cases. Use the raw shipment worksheet with its QA rule, stock, reserved units and order quantity."
                      : "No eligible rows for this change. Try a different option or keep the original."}
            </p>
        {:else if preview}
            {#if preview.rule}
                {@const rule = preview.rule}
                <div class="mt-3 rounded-md bg-muted p-3 text-sm wrap-anywhere">
                    <strong>Proposed rule</strong>
                    <p class="mt-1">
                        If <b>
                            {rule.left}
                            {rule.inclusive ? "≤" : "<"}
                            {rule.right}
                        </b>, use <b>{rule.below}</b>. Otherwise use
                        <b>{rule.above}</b>.
                    </p>
                    <p class="mt-1 text-xs text-muted-foreground">
                        Matches {preview.training_rows} training rows. Check each
                        proposed answer against your actual policy.
                    </p>
                </div>
            {/if}
            <div class="mt-3 flex flex-wrap items-center justify-between gap-2">
                <p class="text-xs text-muted-foreground">
                    {preview.variants.length} suggestions · Less frequent answers
                    first
                </p>
                {#if wrapped}
                    <Button
                        size="sm"
                        variant="link"
                        onclick={() => (showInput = !showInput)}
                    >
                        {showInput ? "Show changes" : "Show full inputs"}
                    </Button>
                {:else if preview.rule}
                    <Button
                        size="sm"
                        variant="link"
                        onclick={() => (showInput = !showInput)}
                    >
                        {showInput ? "Show fields" : "Show JSON"}
                    </Button>
                {/if}
            </div>
            {#if wrapped && !showInput}
                <p class="mt-2 text-sm">
                    Each prompt moves into the JSON field <code>request</code>.
                    The text stays the same.
                </p>
                {#if sharedLine}
                    <p class="mt-1 text-sm break-words text-muted-foreground">
                        First line of each prompt · {sharedLine}
                    </p>
                {/if}
            {/if}
            {#each page as v (v.id)}
                <label
                    class="mt-2 flex cursor-pointer gap-3 rounded-md border p-3 has-checked:border-primary"
                >
                    <input
                        type="checkbox"
                        class="mt-1 shrink-0"
                        aria-label={"Use variant of row " + v.source_row}
                        checked={selected.has(v.id)}
                        disabled={pending ||
                            disabled ||
                            (!selected.has(v.id) && selected.size >= capacity)}
                        onchange={() => toggle(v.id)}
                    />
                    <span
                        class="grid min-w-0 flex-1 gap-2 wrap-anywhere sm:grid-cols-[1fr_minmax(7rem,0.3fr)]"
                    >
                        {#if wrapped && !showInput}
                            <span class="min-w-0">
                                <span
                                    class="mb-1 block text-xs text-muted-foreground"
                                >
                                    Row {v.source_row}
                                </span>
                                <span class="whitespace-pre-wrap">
                                    {v.original.slice(sharedLine.length)}
                                </span>
                            </span>
                        {:else if preview.rule && !showInput}
                            <span
                                class="flex min-w-0 flex-wrap items-start gap-x-6 gap-y-2"
                            >
                                <span class="text-xs text-muted-foreground">
                                    Row {v.source_row}
                                </span>
                                <RecordFields
                                    original={v.original}
                                    input={v.prompt}
                                />
                            </span>
                        {:else}
                            <span class="grid min-w-0 gap-3 sm:grid-cols-2">
                                <span class="whitespace-pre-wrap">
                                    <span
                                        class="mb-1 block text-xs text-muted-foreground"
                                    >
                                        Row {v.source_row}
                                    </span>{v.original}
                                </span>
                                <span class="whitespace-pre-wrap">
                                    <span
                                        class="mb-1 block text-xs text-muted-foreground"
                                    >
                                        New input
                                    </span>{v.prompt}
                                </span>
                            </span>
                        {/if}
                        <span class="whitespace-pre-wrap">
                            <span
                                class="mb-1 block text-xs text-muted-foreground"
                            >
                                {preview.rule || recipe === "reservation-v1"
                                    ? "Proposed answer"
                                    : "Answer"}
                            </span>{#if preview.rule || recipe === "reservation-v1"}<span
                                    class="text-muted-foreground"
                                >
                                    {v.original_answer} →
                                </span>{/if}<span class="font-semibold">
                                {v.answer}
                            </span>
                        </span>
                    </span>
                </label>
            {/each}
            <div class="mt-2 flex flex-wrap items-center gap-2">
                {#if preview.variants.length > pageSize}
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={pending || !offset}
                        onclick={() => (offset -= pageSize)}
                    >
                        Previous
                    </Button>
                    <span class="text-xs">
                        {offset + 1}–{offset + page.length} of {preview.variants
                            .length}
                    </span>
                    <Button
                        variant="outline"
                        size="sm"
                        disabled={pending ||
                            offset + pageSize >= preview.variants.length}
                        onclick={() => (offset += pageSize)}
                    >
                        Next
                    </Button>
                {/if}
                <Button
                    variant="link"
                    size="sm"
                    disabled={pending || disabled || selected.size >= capacity}
                    onclick={() => {
                        for (const v of page)
                            if (!selected.has(v.id)) toggle(v.id);
                    }}
                >
                    Select page
                </Button>
                {#if preview.variants.length > pageSize && preview.variants.length <= capacity}
                    <Button
                        size="sm"
                        variant="link"
                        disabled={pending || disabled}
                        onclick={() => {
                            for (const v of preview?.variants ?? [])
                                selected.add(v.id);
                        }}
                    >
                        Select all {preview.variants.length}
                    </Button>
                {/if}
                {#if selected.size}
                    <Button
                        size="sm"
                        variant="ghost"
                        disabled={pending || disabled}
                        onclick={() => selected.clear()}
                    >
                        Clear selection
                    </Button>
                {/if}
                <Button
                    size="sm"
                    class="sm:ml-auto"
                    onclick={save}
                    disabled={!selected.size || pending || disabled}
                >
                    {pending
                        ? "Saving…"
                        : "Approve " + selected.size + " for training"}
                </Button>
            </div>
            <p class="mt-1 text-xs text-muted-foreground">
                Saves a new dataset. No GPU starts.
            </p>
        {/if}
    {/if}
</div>
