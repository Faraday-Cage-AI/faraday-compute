<script lang="ts">
    import { untrack, onDestroy } from "svelte";
    import { SvelteMap } from "svelte/reactivity";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { modelLabels } from "../inference/model-labels.ts";
    import { filtered, short, timestamp } from "#lib/format/index.ts";
    import {
        openComparison,
        promptPath,
        type Evaluation,
        type Spec,
    } from "./prompt-comparisons.ts";
    import Form from "./prompt-comparison-form.svelte";
    import SavedResults from "./saved-results.svelte";

    const studio = useStudio();
    const labels = $derived(modelLabels(studio));
    let runs = $state.raw<Evaluation[]>([]);
    let notice = $state("");
    let failed = $state(false);
    let adding = $state(false);
    let resume = $state.raw<Evaluation | null>(null);
    let loading = $state(false);
    let comparing = $state.raw<Evaluation[] | null>(null);
    const groups = $derived.by(() => {
        const byKey = new SvelteMap<string, Evaluation[]>();
        for (const run of runs) {
            if (
                !run.comparison_key ||
                run.completed !== run.prompts * 2 ||
                run.completed !== run.claimed
            )
                continue;
            const group = byKey.get(run.comparison_key) ?? [];
            group.push(run);
            byKey.set(run.comparison_key, group);
        }
        return byKey;
    });
    let live = true;
    let sequence = 0;
    const visible = $derived(
        filtered(
            runs,
            (r) =>
                [
                    r.id,
                    r.prompt_set,
                    ...r.models.map((name) => labels(name)),
                ].join(" "),
            studio.filter,
        ),
    );
    async function refresh() {
        if (!studio.connected) return;
        comparing = null;
        const token = ++sequence;
        const current = () => live && token === sequence;
        loading = true;
        try {
            const result = await studio.api<{ items: Evaluation[] }>(
                promptPath,
            );
            if (current()) {
                runs = result.items ?? [];
                failed = false;
            }
        } catch {
            if (current()) failed = true;
        } finally {
            if (current()) loading = false;
        }
    }
    function finish(spec?: Spec, message = "") {
        adding = false;
        resume = null;
        notice = message;
        void refresh();
        if (spec) openComparison(studio, spec.run_id, spec.models);
    }
    $effect(() => {
        if (studio.connected && studio.reviewTab === "replies") {
            untrack(() => void refresh());
        }
    });
    onDestroy(() => (live = false));
</script>

<div class="space-y-3 rounded-xl border bg-card p-4 text-sm">
    {#if comparing}
        <SavedResults runs={comparing} back={() => (comparing = null)} />
    {:else if adding}
        <Form {finish} {resume} />
    {:else}
        <div class="flex flex-wrap items-center justify-between gap-3">
            <div>
                <h3 class="font-medium">Prompts without answers</h3>
                <p class="text-xs text-muted-foreground">
                    Start with a file or paste up to 25 prompts.
                </p>
            </div>
            <Button
                onclick={() => {
                    adding = true;
                    notice = "";
                }}
            >
                Compare prompts
            </Button>
        </div>
        {#if notice}<p role="status">{notice}</p>{/if}
        {#if failed}<p role="alert">
                Couldn’t refresh prompt comparisons.
            </p>{/if}
        {#if visible.length}
            <ul class="divide-y border-t">
                {#each visible as run (run.id)}
                    {@const group = groups.get(run.comparison_key ?? "")}
                    <li
                        class="flex flex-wrap items-center justify-between gap-3 pt-3 pb-2"
                    >
                        <div
                            class="min-w-0 flex-1 basis-52 space-y-1 [overflow-wrap:anywhere]"
                        >
                            <p class="font-medium">
                                {run.models
                                    .map((name) => labels(name))
                                    .join(" · ")}
                            </p>
                            <p class="text-xs text-muted-foreground">
                                {timestamp(run.created_at)} · {run.evidence_kind}
                                · Set {short(run.prompt_set)} · Run {short(
                                    run.id,
                                )}
                            </p>
                            {#if run.completed === run.prompts * 2}
                                <p class="text-xs text-muted-foreground">
                                    {run.prompts}
                                    {run.prompts === 1 ? "prompt" : "prompts"}
                                </p>
                            {:else}
                                <p class="text-xs">
                                    {run.completed} of {run.prompts * 2} requests
                                    confirmed.
                                    {#if run.claimed !== run.completed}
                                        A request is unconfirmed. Refresh and
                                        check usage before sending more.
                                    {:else if run.resume_blocked === "missing_reply"}
                                        The first reply in the unfinished pair
                                        is unavailable. This comparison cannot
                                        resume.
                                    {:else if run.resume_blocked === "operator"}
                                        Only the operator who started this
                                        comparison can resume it.
                                    {/if}
                                </p>
                            {/if}
                        </div>
                        {#if run.can_resume && !run.resume_blocked && run.claimed === run.completed && run.completed < run.prompts * 2}
                            <Button
                                size="sm"
                                onclick={() => {
                                    resume = run;
                                    notice = "";
                                    adding = true;
                                }}
                            >
                                Resume
                            </Button>
                        {/if}
                        {#if group && group.includes(run) && group.length > 1}
                            <Button
                                size="sm"
                                variant="outline"
                                disabled={loading}
                                aria-label={"Compare saved runs for " +
                                    short(run.id)}
                                onclick={() =>
                                    (comparing = [
                                        run,
                                        ...group.filter(
                                            (other) => other.id !== run.id,
                                        ),
                                    ])}
                            >
                                Compare runs
                            </Button>
                        {/if}
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={run.completed < 2}
                            onclick={() =>
                                openComparison(studio, run.id, run.models)}
                        >
                            Review pairs
                        </Button>
                    </li>
                {/each}
            </ul>
        {/if}
        {#if studio.filter && !visible.length && !loading && !failed}<p
                class="text-xs text-muted-foreground"
            >
                No matching prompt comparisons.
            </p>{/if}
        {#if runs.length || failed}
            <Button
                size="sm"
                variant="ghost"
                disabled={loading}
                onclick={refresh}
            >
                Refresh comparisons
            </Button>
        {/if}
    {/if}
</div>
