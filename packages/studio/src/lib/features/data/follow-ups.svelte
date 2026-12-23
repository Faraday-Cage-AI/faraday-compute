<script lang="ts">
    import { onDestroy, untrack } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import LabelReplies from "./label-replies.svelte";
    import { editableCell, type ParsedUpload } from "./upload.ts";
    import type { DataArtifact } from "./types.ts";

    type Case = {
        id: string;
        source_row: number;
        original: string;
        change: string;
        prompt: string;
    };
    type Preview = {
        dataset: string;
        evidence_kind: string;
        preview_digest: string;
        training_rows: number;
        holdout_sha256: { dev: string; test: string };
        cases: Case[];
        model_requests: number;
    };
    type Reply = { id: string; answer: string; model_assisted: boolean };
    let {
        source,
        reviewer,
        disabled,
        allowDrafts,
        useDataset,
        close,
    }: {
        source: DataArtifact;
        reviewer: string;
        disabled: boolean;
        allowDrafts: boolean;
        useDataset: (dataset: DataArtifact) => Promise<void>;
        close: () => void;
    } = $props();
    const studio = useStudio();
    const epoch = studio.epoch;
    const workspace = studio.workspaceId;
    const id = untrack(() => source.id);
    const profile = studio.managed.catalog?.compute?.profile_sha256;
    const api = "/v1/data/datasets/" + id + "/follow-ups";
    const digest = /^[0-9a-f]{64}$/;
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    const current = $derived(
        epoch === studio.epoch &&
            workspace === studio.workspaceId &&
            studio.connected &&
            source.id === id &&
            studio.workspace?.workspace_role !== "viewer" &&
            profile === studio.managed.catalog?.compute?.profile_sha256,
    );
    let situation = $state("mixed");
    let custom = $state("");
    let limit = $state<number | undefined>(10);
    const change = $derived(situation === "custom" ? custom.trim() : undefined);
    const validChange = $derived(
        change === undefined ||
            (!!change &&
                change.length <= 320 &&
                !/[\r\n]/.test(change) &&
                editableCell({ row: 1, data: { change } }, "change") ===
                    change),
    );
    const valid = $derived(
        validChange &&
            limit !== undefined &&
            Number.isInteger(limit) &&
            limit >= 1 &&
            limit <= 20,
    );
    let error = $state("");
    let pending = $state(false);
    let preview = $state.raw<Preview>();
    let replies = $state.raw<Reply[]>();
    let approved = $state(false);
    const labels = $derived({
        paired: false,
        omitted: [],
        rows: (preview?.cases ?? []).map((c) => ({
            row: c.source_row,
            prompt: c.prompt,
            group: null,
        })),
    });
    const request = $derived({
        evidence_kind: source.evidence_kind,
        situation,
        change,
        limit,
    });
    function post<T>(suffix: string, body: unknown) {
        return studio.api<T>(api + suffix, {
            method: "POST",
            headers: profile
                ? { "X-Faraday-Profile-SHA256": profile }
                : undefined,
            body: JSON.stringify(body),
        });
    }
    function intact(dev: string | undefined, test: string | undefined) {
        return (
            digest.test(dev ?? "") &&
            digest.test(test ?? "") &&
            dev === source.files?.["dev.eval.jsonl"] &&
            test === source.files?.["test.eval.jsonl"]
        );
    }
    function reset() {
        error = "";
        approved = false;
        replies = undefined;
        preview = undefined;
    }
    async function generate() {
        if (!current || disabled || pending || !valid || !limit) return;
        pending = true;
        reset();
        try {
            const p = await post<Preview>("/preview", request);
            if (!alive || !current) return;
            if (
                p.dataset !== id ||
                p.evidence_kind !== source.evidence_kind ||
                p.model_requests !== 0 ||
                !digest.test(p.preview_digest) ||
                p.training_rows !== source.counts?.train ||
                !intact(p.holdout_sha256?.dev, p.holdout_sha256?.test) ||
                !Array.isArray(p.cases) ||
                p.cases.length > Math.min(limit, p.training_rows) ||
                new Set(p.cases.map((c) => c.id)).size !== p.cases.length ||
                new Set(p.cases.map((c) => c.source_row)).size !==
                    p.cases.length ||
                p.cases.some(
                    (c) =>
                        !digest.test(c.id) ||
                        !Number.isInteger(c.source_row) ||
                        c.source_row < 1 ||
                        !c.change ||
                        !c.original ||
                        (change !== undefined && c.change !== change) ||
                        c.prompt !==
                            c.original + "\n\nFollow-up\n" + c.change ||
                        c.prompt.length > 4000 ||
                        !editableCell(
                            { row: c.source_row, data: { prompt: c.prompt } },
                            "prompt",
                        ),
                )
            ) {
                throw new Error(
                    "The preview does not match the selected dataset. Refresh and try again.",
                );
            }
            if (!p.cases.length)
                throw new Error(
                    "No matching training requests. Try another situation or shorter text.",
                );
            preview = p;
        } catch (e) {
            if (alive && current)
                error =
                    e instanceof Error
                        ? e.message
                        : "Could not preview follow-ups.";
        } finally {
            pending = false;
        }
    }
    function review(
        data: ParsedUpload,
        paired: boolean,
        assisted: Set<number>,
    ) {
        if (!preview || !current || paired || pending || disabled) return;
        const answers = new Map(data.inputs.map((r) => [r.row, r.data]));
        const selected: Reply[] = [];
        for (const c of preview.cases) {
            const row = answers.get(c.source_row);
            if (!row) continue;
            if (
                row.prompt !== c.prompt ||
                typeof row.answer !== "string" ||
                !row.answer.trim()
            )
                return;
            selected.push({
                id: c.id,
                answer: row.answer,
                model_assisted: assisted.has(c.source_row),
            });
        }
        if (!selected.length || selected.length !== data.inputs.length) return;
        approved = false;
        error = "";
        replies = selected;
    }
    async function save() {
        if (
            !approved ||
            !current ||
            disabled ||
            !reviewer ||
            !preview ||
            !replies?.length ||
            pending
        )
            return;
        error = "";
        pending = true;
        try {
            const { dataset: d } = await post<{ dataset: DataArtifact }>("", {
                ...request,
                preview_digest: preview.preview_digest,
                replies,
                approved_by: reviewer,
                approved_for_training: true,
            });
            if (!alive || !current) return;
            if (
                !digest.test(d.id) ||
                d.id === id ||
                d.kind !== "datasets" ||
                d.project !== source.project ||
                d.evidence_kind !== source.evidence_kind ||
                d.training_variants?.source_dataset !== id ||
                d.training_variants.recipe !== "follow-up-v1" ||
                d.training_variants.added !== replies.length ||
                d.counts?.train !== preview.training_rows + replies.length ||
                d.counts.dev !== source.counts?.dev ||
                d.counts.test !== source.counts?.test ||
                !intact(
                    d.files?.["dev.eval.jsonl"],
                    d.files?.["test.eval.jsonl"],
                )
            ) {
                throw new Error(
                    "The new dataset could not be verified. Check Data before continuing.",
                );
            }
            await useDataset(d);
        } catch (e) {
            if (alive && current) {
                approved = false;
                error =
                    e instanceof Error
                        ? e.message
                        : "Check Data before saving again.";
            }
        } finally {
            pending = false;
        }
    }
</script>

<section
    class="mt-4 min-w-0 space-y-3 rounded-lg border p-4 text-sm"
    aria-label="Training follow-ups"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="font-semibold">Add follow-ups</h3>
        <Button size="sm" variant="ghost" disabled={pending} onclick={close}>
            Keep original dataset
        </Button>
    </div>
    {#if !current}
        <p role="alert">
            The connection or workspace changed. Reopen the dataset to continue.
        </p>
    {:else if !preview}
        <p class="text-muted-foreground">
            Change the situation for a training request, then review a new
            answer. Development and test cases stay fixed.
        </p>
        <fieldset
            disabled={pending || disabled}
            class="grid min-w-0 gap-3 sm:grid-cols-[1fr_9rem]"
        >
            <label class="min-w-0 font-medium">
                Situation
                <select
                    class="mt-1 block h-10 w-full rounded-lg border bg-background px-2 font-normal"
                    bind:value={situation}
                >
                    <option value="mixed">Mix of situations</option>
                    <option value="deadline">Decision needed today</option>
                    <option value="no-phone">Written replies only</option>
                    <option value="missing-id">Missing reference number</option>
                    <option value="delegate">Someone else is helping</option>
                    <option value="retry">First attempt failed</option>
                    <option value="custom">Write a follow-up</option>
                </select>
            </label>
            <label class="font-medium">
                Max follow-ups
                <input
                    class="mt-1 block h-10 w-full rounded-lg border bg-background px-2 font-normal"
                    type="number"
                    min="1"
                    max="20"
                    step="1"
                    bind:value={limit}
                />
            </label>
            {#if situation === "custom"}
                <label class="font-medium sm:col-span-2">
                    New message
                    <input
                        class="mt-1 block h-10 w-full rounded-lg border bg-background px-2 font-normal"
                        placeholder="Our receiving desk closes at noon. What can we do?"
                        maxlength="320"
                        bind:value={custom}
                    />
                </label>
                <p class="text-xs text-muted-foreground sm:col-span-2">
                    Use the same message for each request. Leave out private
                    details and answers.
                </p>
                {#if custom.trim() && !validChange}<p role="alert">
                        Remove private or unsupported text.
                    </p>{/if}
            {/if}
        </fieldset>
        <div class="flex flex-wrap items-center gap-3">
            <Button
                size="sm"
                disabled={disabled || pending || !valid}
                onclick={generate}
            >
                {pending ? "Preparing…" : "Preview follow-ups"}
            </Button>
            <span class="text-xs text-muted-foreground">
                No model calls. Nothing saved.
            </span>
        </div>
    {:else}
        <div hidden={!!replies}>
            <p class="text-muted-foreground">
                Skip changes that don’t fit. The original answer stays out.
            </p>
            <LabelReplies
                source={labels}
                allowPairs={false}
                requirePairs={false}
                supplemental
                {profile}
                allowDrafts={allowDrafts && !disabled}
                finish={review}
                cancel={reset}
            />
        </div>
        {#if replies}
            <p>
                {replies.length} of {preview.cases.length} follow-ups will be added
                to training.
            </p>
            {#each replies as reply (reply.id)}
                {@const item = preview.cases.find((c) => c.id === reply.id)}
                <div
                    class="space-y-2 rounded-lg border p-3 [overflow-wrap:anywhere]"
                >
                    <p class="text-xs text-muted-foreground">
                        Row {item?.source_row}{reply.model_assisted
                            ? " · Model assisted"
                            : ""}
                    </p>
                    <p class="whitespace-pre-wrap" dir="auto">{item?.prompt}</p>
                    <p
                        class="border-t pt-2 font-medium whitespace-pre-wrap"
                        dir="auto"
                    >
                        {reply.answer}
                    </p>
                </div>
            {/each}
            <label class="flex items-start gap-2">
                <input
                    type="checkbox"
                    class="mt-1"
                    disabled={pending || disabled}
                    bind:checked={approved}
                />
                I reviewed these replies and have permission to add them to training
                as {reviewer}.
            </label>
            <div class="flex flex-wrap items-center gap-2">
                <Button
                    size="sm"
                    disabled={pending || disabled || !approved || !reviewer}
                    onclick={save}
                >
                    {pending ? "Saving…" : "Save training version"}
                </Button>
                <Button
                    size="sm"
                    variant="outline"
                    disabled={pending}
                    onclick={() => {
                        replies = undefined;
                        error = "";
                        approved = false;
                    }}
                >
                    Back to review
                </Button>
            </div>
            <p class="text-xs text-muted-foreground">
                The original dataset stays available. Saving starts no training
                job.
            </p>
        {/if}
    {/if}
    {#if error}<p class="text-destructive" role="alert">{error}</p>{/if}
</section>
