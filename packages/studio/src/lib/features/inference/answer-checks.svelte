<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { useStudio } from "#lib/state/context.ts";
    import { openTrace } from "#lib/features/traces/open.ts";
    import {
        requestExamples,
        type PracticeSet,
    } from "#lib/features/data/synthetic.ts";
    import {
        reason,
        describe,
        draftRule,
        type CheckReport,
        type Example,
    } from "./checks.ts";
    import CheckEditor from "./check-editor.svelte";
    import CheckResults from "./check-results.svelte";

    let {
        report,
        limit,
        refresh,
        practice,
    }: {
        report?: CheckReport;
        limit: number;
        refresh: () => void;
        practice?: (set: PracticeSet) => void;
    } = $props();
    const studio = useStudio();
    let editing = $state(false);
    let example = $state.raw<Example | null>(null);
    let filter = $state("");
    let page = $state(0);
    const pageSize = 5;
    const editable = $derived(
        studio.workspace?.workspace_role !== "viewer" &&
            report?.scope === "available",
    );
    const active = $derived(report && report.settings.rule.mode !== "off");
    const flags = $derived(
        (report?.results.flags ?? [])
            .filter((x) => !filter || reason(x) === filter)
            .sort((a, b) => Number(b.reviewable) - Number(a.reviewable)),
    );
    const scopeHelp = {
        available: "",
        capture_off: "This endpoint has no trace capture.",
        output_denied: "This endpoint does not capture reply text.",
        evaluation_denied: "These replies lack evaluation permission.",
    };
    // Preserve an open draft or a selected group while watching replies.
    export function busy() {
        return editing || example !== null || filter !== "" || page > 0;
    }
    let disposed = false;
    async function practiceRule() {
        const rule = report?.settings.rule;
        if (!editable || rule?.mode !== "numeric" || !rule.numeric || !practice)
            return;
        const epoch = studio.epoch,
            view = studio.viewGeneration;
        const numeric = draftRule("numeric", [], "", rule.numeric).numeric;
        if (!numeric) return;
        const recipe = {
            ...numeric,
            count: 60,
            edge_percent: 50,
            pairs: false,
            seed: crypto.getRandomValues(new Uint32Array(1))[0] >>> 1,
        };
        const data = await requestExamples(studio, recipe);
        if (
            !disposed &&
            !editing &&
            studio.connected &&
            studio.epoch === epoch &&
            studio.viewGeneration === view &&
            editable &&
            report?.settings.rule === rule
        )
            practice({ recipe, data });
    }
    onDestroy(() => {
        disposed = true;
    });
    async function tryExample() {
        const epoch = studio.epoch;
        const result = await studio.api<Example>(
            "/v1/inference/checks/example",
        );
        if (
            !disposed &&
            studio.epoch === epoch &&
            result.synthetic === true &&
            result.model_requests === 0
        )
            example = result;
    }
</script>

<section
    aria-label="Answer checks"
    class="grid min-w-0 gap-4 rounded-lg border bg-card p-4 text-sm"
>
    {#if editing && editable && report}
        <CheckEditor
            {report}
            {limit}
            close={() => (editing = false)}
            {refresh}
        />
    {:else}
        <div class="flex flex-wrap items-center justify-between gap-3">
            <div class="min-w-0 flex-1 basis-56">
                <h3 class="font-medium">Answer checks</h3>
                <p class="mt-1 text-xs break-words text-muted-foreground">
                    {#if active && report}
                        {describe(report.settings.rule)}
                    {:else if report && report.scope !== "available"}
                        {scopeHelp[report.scope]} Choose an endpoint with approved
                        output capture for evaluation.
                    {:else}
                        Check JSON, labels, calculations or order decisions on
                        refresh.
                    {/if}
                </p>
            </div>
            <div class="flex flex-wrap items-center gap-2">
                {#if !active}
                    {#if example}
                        <Button
                            size="sm"
                            variant="ghost"
                            onclick={() => (example = null)}
                        >
                            Hide sample
                        </Button>
                    {:else}
                        <ActionButton
                            size="sm"
                            variant="outline"
                            action={tryExample}
                        >
                            Try sample
                        </ActionButton>
                    {/if}
                {/if}
                {#if editable}
                    <Button
                        size="sm"
                        variant={active ? "outline" : "default"}
                        onclick={() => {
                            editing = true;
                            example = null;
                        }}
                    >
                        {active ? "Edit check" : "Add check"}
                    </Button>
                {/if}
            </div>
        </div>
        {#if active && report}
            <CheckResults
                counts={report.results.current}
                previous={report.results.previous}
                reasons={report.results.reasons}
                selected={filter}
                onFilter={(key) => {
                    filter = key;
                    page = 0;
                }}
            />
            {#if editable && practice && report.settings.rule.mode === "numeric" && report.settings.rule.numeric}
                <div
                    class="flex flex-wrap items-center justify-between gap-3 border-t pt-3"
                >
                    <p
                        class="min-w-0 flex-1 basis-48 text-xs text-muted-foreground"
                    >
                        Practice this rule with new numbers. No captured values
                        are copied.
                    </p>
                    <ActionButton
                        size="sm"
                        variant="outline"
                        action={practiceRule}
                    >
                        Preview 60 cases for this rule
                    </ActionButton>
                </div>
            {/if}
            {#if flags.length}
                <div
                    class="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground"
                >
                    <span>
                        {page * pageSize + 1}–{Math.min(
                            pageSize * (page + 1),
                            flags.length,
                        )} of {flags.length} flags · Unreviewed first
                    </span>
                    {#if filter}<Button
                            variant="link"
                            size="sm"
                            onclick={() => {
                                page = 0;
                                filter = "";
                            }}
                        >
                            Show all flags
                        </Button>{/if}
                </div>
                <div class="divide-y border-t">
                    {#each flags.slice(page * pageSize, (page + 1) * pageSize) as item (item.request_id)}
                        <div
                            class="flex flex-wrap items-center justify-between gap-2 py-2"
                        >
                            <div class="min-w-0">
                                <p class="wrap-anywhere">{reason(item)}</p>
                                <span class="text-xs text-muted-foreground">
                                    {item.request_id.slice(0, 8)} · {item.grade ===
                                    "correct"
                                        ? "Graded correct"
                                        : item.grade === "incorrect"
                                          ? "Graded incorrect"
                                          : "No grade"}
                                </span>
                            </div>
                            <Button
                                size="sm"
                                variant="outline"
                                onclick={() =>
                                    openTrace(studio, { id: item.trace_id })}
                            >
                                {item.reviewable && editable
                                    ? "Review reply"
                                    : "Open trace"}
                            </Button>
                        </div>
                    {/each}
                </div>
                {#if flags.length > pageSize}
                    <div class="flex justify-end gap-2">
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={page === 0}
                            onclick={() => page--}
                        >
                            Previous flags
                        </Button>
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={(page + 1) * pageSize >= flags.length}
                            onclick={() => page++}
                        >
                            Next flags
                        </Button>
                    </div>
                {/if}
            {/if}
        {:else if example}
            <div class="grid gap-3 border-t pt-3">
                <h4 class="font-medium">Synthetic example · stock decisions</h4>
                <p class="text-xs text-muted-foreground">
                    Six replies to the same task. The expected answer is <code>
                        {'{"decision":"ship","units":3}'}
                    </code>.
                </p>
                <p>{describe(example.rule)}</p>
                <CheckResults
                    counts={example.results}
                    reasons={example.reasons}
                />
                <p class="text-xs text-muted-foreground">
                    The check missed a “hold” decision with valid fields. A
                    reviewed answer caught the mistake.
                </p>
            </div>
        {/if}
    {/if}
</section>
