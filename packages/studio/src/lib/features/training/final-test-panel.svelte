<!--
    @component
    Test one reviewed checkpoint on the reserved split. Keep admission separate from trial review.
-->
<script lang="ts">
    import CheckpointPrediction from "./checkpoint-prediction.svelte";
    import { onMount } from "svelte";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { short } from "#lib/format/index.ts";
    import { useStudio } from "#lib/state/context.ts";

    interface TestPlan {
        run_id: string;
        source_id: string;
        artifact_sha256: string;
        base_model_sha256: string;
        test_sha256: string;
        trial: number;
        metric: "exact_match" | "json_match" | "replay";
        cases: number;
        timeout_seconds: number;
        evidence_kind: "synthetic" | "customer";
        min_accuracy_pct: number;
        min_latency_reduction_pct?: number;
        max_p95_ms: number | null;
    }
    interface Score {
        correct: number;
        total: number;
        p50_ms: number;
        p95_ms: number;
        elapsed_ms: number;
    }
    const labels = {
        improved: "Checkpoint improved",
        regression: "Lost previously correct answers",
        no_gain: "No accuracy gain",
        below_target: "Below the accuracy target",
        too_slow: "Over the p95 limit",
    };
    type Report = { plan: TestPlan } & (
        | { state: "running" | "timed_out" | "failed" }
        | {
              state: "completed";
              decision: keyof typeof labels;
              regressions: number;
              baseline: Score;
              candidate: Score;
          }
    );
    interface Preview {
        plan: TestPlan;
        test_id: string;
    }
    let {
        runId,
        artifact,
        viewer,
        locked = $bindable(false),
    }: {
        runId: string;
        artifact: string;
        viewer: boolean;
        locked?: boolean;
    } = $props();
    const studio = useStudio();
    const epoch = studio.epoch;
    const poll = "training.finalTest";
    const path = $derived("/v1/improvements/" + runId + "/final-test");
    let mounted = false;
    const current = () => mounted && studio.connected && studio.epoch === epoch;
    let report = $state<Report | null>(null);
    let preview = $state<Preview>();
    let used = $state(false);
    let previous = $state<Report>();
    let loading = $state(true);
    let paused = $state(false);
    const spec = $derived(report?.plan ?? preview?.plan);
    function check(plan: TestPlan) {
        if (plan.run_id !== runId || plan.artifact_sha256 !== artifact)
            throw new Error("The checkpoint changed. Reopen the draft.");
    }
    async function latest() {
        const { test, test_used, previous_test } = await studio.api<{
            test: Report | null;
            test_used?: boolean;
            previous_test?: Report;
        }>(path);
        if (current() && !test) {
            used = test_used === true;
            previous = previous_test;
        }
        if (test) check(test.plan);
        return test;
    }
    function follow(value: Report | null) {
        if (!current()) return;
        report = value;
        paused = false;
        locked = value?.state === "running";
        if (!locked) return;
        studio.polls.start(poll, {
            scope: "detail",
            delay: 1000,
            run: async (tick) => {
                if (!current() || !tick.active) return null;
                try {
                    const next = await latest();
                    if (!current() || !tick.active) return null;
                    if (!next) throw new Error("Waiting for the saved test.");
                    report = next;
                    paused = false;
                    locked = next.state === "running";
                    return locked ? 2000 : null;
                } catch {
                    if (current() && tick.active) paused = true;
                    return 4000;
                }
            },
        });
    }
    async function load() {
        loading = true;
        try {
            follow(await latest());
        } catch {
            if (current()) paused = true;
        } finally {
            if (current()) loading = false;
        }
    }
    onMount(() => {
        mounted = true;
        void load();
        return () => {
            mounted = false;
            studio.polls.stop(poll);
            locked = false;
        };
    });
    async function review() {
        if (viewer || !current() || report || locked) return;
        let next: Preview;
        try {
            next = await studio.post<Preview>(path + "/preview", {});
        } catch (error) {
            if (current()) await load();
            if (current() && !report && !used) throw error;
            return;
        }
        if (!current()) return;
        check(next.plan);
        preview = next;
    }
    async function start() {
        if (viewer || !current() || !preview || report || locked) return;
        check(preview.plan);
        locked = true;
        const approved = preview;
        preview = undefined;
        try {
            const value = await studio.post<Report>(path, {
                approved_test_id: approved.test_id,
            });
            if (!current()) return;
            check(value.plan);
            follow(value);
        } catch (error) {
            if (current()) await load();
            if (current() && !report && !used) throw error;
        }
    }
</script>

<section
    aria-label="Final test"
    class="space-y-2 rounded-md border bg-background p-3 text-xs"
>
    <div class="flex flex-wrap items-baseline justify-between gap-1">
        <h4 class="text-sm font-medium">Final test</h4>
        {#if spec}
            <span class="text-muted-foreground">
                {spec.cases}
                {spec.evidence_kind === "synthetic" ? "synthetic" : "customer"} cases
                · Local
            </span>
        {/if}
    </div>
    {#if paused}
        <p role="status">
            Test updates paused.{report?.state === "running"
                ? " Retrying…"
                : ""}
        </p>
        {#if !report}<ActionButton size="sm" variant="outline" action={load}>
                Check status
            </ActionButton>{/if}
    {:else if loading}
        <p role="status">Checking for saved scores…</p>
    {:else if report?.state === "completed"}
        {@const fixed =
            report.candidate.correct -
            report.baseline.correct +
            report.regressions}
        <strong role="status">
            {#if report.plan.min_latency_reduction_pct && report.baseline.correct === report.candidate.correct && (report.decision === "improved" || report.decision === "no_gain")}
                {report.decision === "improved"
                    ? "Faster at equal accuracy"
                    : "Time target missed"}
            {:else}
                {labels[report.decision]}
            {/if}
        </strong>
        <table class="w-full text-right tabular-nums">
            <thead class="text-muted-foreground">
                <tr>
                    <th class="text-left font-normal">Model</th><th
                        class="font-normal"
                    >
                        Correct
                    </th>
                    <th class="font-normal">p50 ms</th><th class="font-normal">
                        p95 ms
                    </th>
                    {#if report.plan.min_latency_reduction_pct}
                        <th class="font-normal">Total ms</th>
                    {/if}
                </tr>
            </thead>
            <tbody>
                {#each [report.baseline, report.candidate] as score, i (i)}
                    <tr class="border-b last:border-0">
                        <th scope="row" class="py-1.5 text-left font-medium">
                            {i ? "Trial " + report.plan.trial : "Base"}
                        </th>
                        <td>{score.correct}/{score.total}</td><td>
                            {score.p50_ms.toFixed(1)}
                        </td><td>{score.p95_ms.toFixed(1)}</td>
                        {#if report.plan.min_latency_reduction_pct}
                            <td>{score.elapsed_ms.toFixed(1)}</td>
                        {/if}
                    </tr>
                {/each}
            </tbody>
        </table>
        <p>
            {fixed} fixed · {report.regressions} lost · {report.plan.cases -
                report.candidate.correct -
                report.regressions} missed by both
        </p>
        {#if report.plan.min_latency_reduction_pct}
            <p>
                On a tie, p95 and total time must each fall by at least {report
                    .plan.min_latency_reduction_pct}%.
            </p>
        {/if}
        <p class="text-muted-foreground">Times exclude model loading.</p>
        {#if report.decision === "improved" && !viewer}
            <CheckpointPrediction
                checkpoint={report.plan}
                bind:pending={locked}
            />
        {/if}
    {:else if report?.state === "running" || locked}
        <p role="status">
            Comparing the base model and checkpoint on the same cases…
        </p>
    {:else if report}
        <p role="status">
            Test {report.state === "timed_out" ? "timed out" : "failed"}. No
            scores were saved. Use a fresh test set for another comparison.
        </p>
    {:else if used}
        <p role="status">
            Another comparison used this test set. Use a fresh set to test this
            checkpoint.
        </p>
        {#if previous}
            <details>
                <summary class="cursor-pointer">
                    Earlier test · {short(previous.plan.run_id)}
                </summary>
                {#if previous.state === "completed"}
                    <p class="mt-2">
                        Base {previous.baseline.correct}/{previous.plan.cases} → Earlier
                        checkpoint {previous.candidate.correct}/{previous.plan
                            .cases} correct
                    </p>
                {:else}
                    <p class="mt-2">
                        {previous.state === "running"
                            ? "Running"
                            : "No scores available"}
                    </p>
                {/if}
                <p class="mt-1 break-all text-muted-foreground">
                    Earlier checkpoint SHA-256 · {previous.plan.artifact_sha256}
                </p>
            </details>
        {/if}
    {:else if preview && !viewer}
        <p>
            Compare the base model with trial {preview.plan.trial}. This uses
            the reserved test set once, even if the worker stops.
        </p>
        <p class="text-muted-foreground">
            Up to {preview.plan.timeout_seconds} seconds
            {#if preview.plan.min_accuracy_pct}
                · Minimum {preview.plan.min_accuracy_pct}% correct{/if}
            {#if preview.plan.max_p95_ms}
                · p95 ≤ {preview.plan.max_p95_ms} ms{/if}
            {#if preview.plan.min_latency_reduction_pct}
                · On a tie, cut p95 and total time by ≥ {preview.plan
                    .min_latency_reduction_pct}%
            {/if}
        </p>
        <div class="flex flex-wrap gap-2">
            <ActionButton size="sm" action={start}>Run final test</ActionButton>
            <Button
                size="sm"
                variant="outline"
                onclick={() => (preview = undefined)}
            >
                Cancel
            </Button>
        </div>
    {:else}
        <p class="text-muted-foreground">
            Compare this checkpoint with the base model on cases held out of
            training and trial selection.
        </p>
        {#if !viewer}
            <ActionButton size="sm" variant="outline" action={review}>
                Review final test
            </ActionButton>
        {/if}
    {/if}
    {#if spec}
        <details class="text-muted-foreground">
            <summary class="cursor-pointer">Test set and models</summary>
            <p>Source · {short(spec.source_id)}</p>
            <p class="break-all">Test SHA-256 · {spec.test_sha256}</p>
            <p class="break-all">Base SHA-256 · {spec.base_model_sha256}</p>
            <p class="break-all">Checkpoint SHA-256 · {spec.artifact_sha256}</p>
        </details>
    {/if}
</section>
