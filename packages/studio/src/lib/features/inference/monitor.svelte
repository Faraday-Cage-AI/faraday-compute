<script lang="ts">
    import { modelLabels } from "#lib/features/inference/model-labels.ts";
    import { untrack } from "svelte";
    import RefreshCwIcon from "@lucide/svelte/icons/refresh-cw";
    import ActionButton from "#lib/components/studio/action-button.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { openTrace } from "#lib/features/traces/open.ts";
    import { showTraceEnvironmentPlan } from "#lib/features/traces/detail/environment-plan.ts";
    import type { TraceEnvironmentPlan } from "#lib/features/traces/detail/types.ts";
    import { useStudio } from "#lib/state/context.ts";
    import Practice from "./practice.svelte";
    import type {
        PracticeTask,
        PracticeSet,
    } from "#lib/features/data/synthetic.ts";
    import UploadTrainer from "#lib/features/data/upload-trainer.svelte";
    import AnswerChecks from "./answer-checks.svelte";
    import type { CheckReport } from "./checks.ts";
    import { openInferenceRequest } from "./open.ts";
    import { selectInferenceView } from "./catalog/catalog.ts";

    const labels = {
        delivery_error: "Delivery failed",
        unknown: "Delivery unknown",
        slow: "Over target",
        truncated: "Output limit reached",
        correction: "Expert correction",
        reported_failure: "Reported failure",
        new_evidence: "Outcome changed",
        unverified_trace: "Trace could not be verified",
    };
    const differences = {
        missing_answer: "Missing answer",
        invalid_json: "Invalid JSON",
        missing_field: "Missing field",
        extra_field: "Extra field",
        wrong_type: "Wrong value type",
        wrong_number: "Wrong number",
        wrong_value: "Wrong value",
        text_mismatch: "Different text",
    } as const;
    type Report = {
        endpoint: string;
        endpoint_digest: string;
        requests: number;
        completed: number;
        failed: number;
        pending: number;
        unknown: number;
        grouped: number;
        batch_groups: number;
        p50_ms: number | null;
        p95_ms: number | null;
        target_ms: number;
        above_target: number;
        priced: number;
        estimated_token_usd: number;
        token_usd_per_1000_correct: number | null;
        reviewed: number;
        correct: number;
        reported_failures: number;
        trace_coverage: number;
        adaptive_supported: boolean;
        answer_checks?: CheckReport;
        practice_tasks?: Partial<Record<PracticeTask, number>>;
        corrections?: {
            reason: keyof typeof differences;
            count: number;
            trace_id: string;
        }[];
        flagged: number;
        next_review: string | null;
        duplicate_reviews: number;
        approved_trace_ids: Partial<
            Record<"exact_match" | "json_match", string[]>
        >;
        attention: {
            request_id: string;
            trace_id: string | null;
            reasons: (keyof typeof labels)[];
            elapsed_ms: number | null;
        }[];
    };
    const studio = useStudio();
    const modelLabel = $derived(modelLabels(studio));
    let selected = $state("");
    let limit = $state(100);
    let target = $state(1000);
    let refresh = $state(0);
    let live = $state(false);
    let practice = $state.raw<{
        epoch: number;
        value: PracticeSet | "custom";
    } | null>(null);
    function closePractice() {
        practice = null;
        refresh++;
    }
    let panel = $state<ReturnType<typeof AnswerChecks>>();
    let wasReviewing = false;
    $effect(() => {
        if (studio.detail?.view === "trace") wasReviewing = true;
        else if (!studio.detail && wasReviewing) {
            wasReviewing = false;
            untrack(() => {
                if (!panel?.busy()) refresh++;
            });
        }
    });
    let report = $state.raw<Report | null>(null);
    let problem = $state(false);
    const endpoint = $derived(
        studio.endpoints.find((e) => e.config.name === selected) ??
            studio.endpoints[0],
    );
    const name = $derived(endpoint?.config.name);
    const formatMs = (n: number | null) =>
        n == null ? "—" : Math.round(n).toLocaleString() + " ms";
    const usd = (n: number) =>
        "$" +
        n.toLocaleString("en-US", {
            minimumFractionDigits: 2,
            maximumFractionDigits: 8,
        });

    const metrics = (r: Report) => [
        [
            "Delivered",
            r.completed + " / " + r.requests,
            r.pending +
                " pending · " +
                r.failed +
                " failed · " +
                r.unknown +
                " unknown",
        ],
        [
            "p95 latency",
            formatMs(r.p95_ms),
            formatMs(r.p50_ms) + " median · " + r.above_target + " over target",
        ],
        [
            "Correct on review",
            r.reviewed ? r.correct + " / " + r.reviewed : "No grades",
            r.reported_failures + " reported failures",
        ],
        [
            "Token estimate",
            r.priced ? usd(r.estimated_token_usd) : "Unpriced",
            r.token_usd_per_1000_correct === null
                ? r.priced + " of " + r.requests + " priced"
                : usd(r.token_usd_per_1000_correct) + " / 1,000 correct",
        ],
    ];
    const headers =
        "X-Faraday-Queue-Seconds: 15\nX-Faraday-Batch-Window-Ms: auto";
    $effect(() => {
        const id = name;
        const digest = endpoint?.digest;
        const epoch = studio.epoch;
        const requested = target;
        const size = limit;
        const revision = refresh;
        problem = false;
        report = null;
        if (!studio.connected || !id) return;
        const controller = new AbortController();
        const active = () =>
            !controller.signal.aborted &&
            epoch === studio.epoch &&
            revision === refresh &&
            id === name &&
            requested === target &&
            size === limit;
        const path =
            "/v1/inference/endpoints/" +
            encodeURIComponent(id) +
            "/monitor?limit=" +
            size +
            "&target_ms=" +
            requested;
        let loading = false;
        const paused = () =>
            !live ||
            document.hidden ||
            studio.detail ||
            studio.form ||
            practice ||
            panel?.busy();
        async function load(automatic: boolean) {
            if (loading || !active() || (automatic && paused())) return;
            loading = true;
            try {
                const data = await studio.api<Report>(path, {
                    signal: controller.signal,
                });
                if (!active() || (automatic && paused())) return;
                if (
                    data.endpoint !== id ||
                    (digest && data.endpoint_digest !== digest) ||
                    (data.answer_checks &&
                        (data.answer_checks.endpoint !== id ||
                            data.answer_checks.endpoint_digest !==
                                data.endpoint_digest ||
                            data.answer_checks.results.current.requests !==
                                data.requests)) ||
                    data.target_ms !== requested ||
                    data.requests > size
                )
                    throw new Error();
                if (
                    !automatic ||
                    JSON.stringify(report) !== JSON.stringify(data)
                )
                    report = data;
                problem = false;
            } catch {
                if (active() && (!automatic || !paused())) {
                    problem = true;
                    report = null;
                    live = false;
                }
            } finally {
                loading = false;
            }
        }
        untrack(() => void load(false));
        const timer = window.setInterval(() => void load(true), 15000);
        return () => {
            window.clearInterval(timer);
            controller.abort();
        };
    });

    async function preview(current: Report, ids: string[], metric: string) {
        const epoch = studio.epoch;
        const view = studio.viewGeneration;
        const selection = {
            name:
                current.endpoint.slice(0, 49) +
                (metric === "json_match" ? "-json-review" : "-review"),
            trace_ids: ids,
        };
        const plan = await studio.post<TraceEnvironmentPlan>(
            "/v1/traces/environment-plan",
            selection,
        );
        if (
            epoch !== studio.epoch ||
            view !== studio.viewGeneration ||
            current !== report ||
            studio.page !== "inference" ||
            studio.inference.view !== "monitor"
        )
            return;
        if (
            plan.selection.name !== selection.name ||
            plan.selection.trace_ids.length !== ids.length ||
            !ids.every((id) => plan.selection.trace_ids.includes(id))
        )
            throw new Error("Refresh and check the reviewed examples.");
        studio.traceEnvironmentPreview = { plan, epoch, started: false };
        showTraceEnvironmentPlan(studio, plan);
    }
</script>

<section class="flex flex-col gap-4 text-sm" aria-label="Endpoint monitor">
    {#if !studio.connected}
        <p>Connect to see request history.</p>
    {:else if practice && practice.epoch === studio.epoch}
        <UploadTrainer
            generate
            practiceSet={practice.value === "custom"
                ? undefined
                : practice.value}
            close={closePractice}
        />
    {:else if !name}
        {#if studio.workspace?.eval_suites && studio.workspace.workspace_role !== "viewer" && !studio.managed.error && !studio.managed.catalog?.project}
            <Practice
                sample
                tasks={{}}
                open={(value) => (practice = { epoch: studio.epoch, value })}
            />
        {:else}
            <p>Add an endpoint to see request history.</p>
        {/if}
        <AnswerChecks {limit} refresh={() => refresh++} />
    {:else}
        <div class="flex flex-wrap items-end gap-3">
            <label
                class="grid min-w-0 grow basis-full gap-1 text-xs text-muted-foreground sm:basis-64"
            >
                Endpoint
                <select
                    class="h-9 w-full min-w-0 rounded-md border bg-background px-3 text-sm text-foreground"
                    value={name}
                    onchange={(e) => (selected = e.currentTarget.value)}
                >
                    {#each studio.endpoints as e (e.config.name)}<option
                            value={e.config.name}
                        >
                            {modelLabel(e.config.name)}
                        </option>{/each}
                </select>
            </label>
            <label class="grid gap-1 text-xs text-muted-foreground">
                Recent requests
                <select
                    class="h-9 rounded-md border bg-background px-3 text-sm text-foreground"
                    bind:value={limit}
                >
                    {#each [25, 100, 256] as n (n)}<option value={n}>
                            {n}
                        </option>{/each}
                </select>
            </label>
            <label class="grid gap-1 text-xs text-muted-foreground">
                Latency target
                <select
                    class="h-9 rounded-md border bg-background px-3 text-sm text-foreground"
                    bind:value={target}
                >
                    {#each [100, 250, 500, 1000, 2000, 5000, 10000] as n (n)}<option
                            value={n}
                        >
                            {formatMs(n)}
                        </option>{/each}
                </select>
            </label>
            <label class="flex h-9 items-center gap-2 text-xs">
                <input type="checkbox" bind:checked={live} disabled={problem} />
                Live · 15s
            </label>
            <Button variant="outline" onclick={() => refresh++}>
                <RefreshCwIcon data-icon="inline-start" />Refresh
            </Button>
        </div>
        {#if problem}
            <p role="alert">
                Couldn’t verify this endpoint’s history. Refresh to try again.
            </p>
        {:else if !report}
            <p role="status">Reading request history…</p>
        {:else}
            {@const r = report}
            {#snippet checks()}
                {#if r.answer_checks}
                    {#key r}
                        <AnswerChecks
                            bind:this={panel}
                            report={r.answer_checks}
                            practice={(value) =>
                                (practice = { epoch: studio.epoch, value })}
                            {limit}
                            refresh={() => refresh++}
                        />
                    {/key}
                {/if}
            {/snippet}
            {#if r.requests === 0}
                {@render checks()}
                <div class="rounded-lg border p-5">
                    <p class="mb-3 font-medium break-all">
                        No requests yet for {modelLabel(r.endpoint)}.
                    </p>
                    <Button
                        variant="outline"
                        onclick={() =>
                            selectInferenceView(studio, "playground")}
                    >
                        Open playground
                    </Button>
                </div>
            {:else}
                <dl class="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                    {#each metrics(r) as metric (metric[0])}
                        <div class="rounded-lg border bg-card p-4">
                            <dt class="text-xs text-muted-foreground">
                                {metric[0]}
                            </dt>
                            <dd class="mt-1 text-xl font-medium tabular-nums">
                                {metric[1]}
                            </dd>
                            <dd class="mt-1 text-xs text-muted-foreground">
                                {metric[2]}
                            </dd>
                        </div>
                    {/each}
                </dl>
                {#if r.corrections?.length}
                    <div class="rounded-lg border bg-card">
                        <div
                            class="flex flex-wrap items-center gap-2 px-4 py-3"
                        >
                            <div class="mr-auto">
                                <h3 class="font-medium">
                                    Review corrections · {r.reviewed -
                                        r.correct}
                                </h3>
                                <p class="text-xs text-muted-foreground">
                                    Open the latest example of each mistake.
                                </p>
                            </div>
                            {#each r.corrections as group (group.reason)}
                                <Button
                                    variant="outline"
                                    size="sm"
                                    onclick={() =>
                                        openTrace(studio, {
                                            id: group.trace_id,
                                        })}
                                >
                                    {differences[group.reason]} · {group.count}
                                </Button>
                            {/each}
                        </div>
                        {#if studio.workspace?.workspace_role !== "viewer"}
                            {#key r.endpoint}
                                <Practice
                                    tasks={r.practice_tasks ?? {}}
                                    open={(value) =>
                                        (practice = {
                                            epoch: studio.epoch,
                                            value,
                                        })}
                                />
                            {/key}
                        {/if}
                    </div>
                {/if}
                {@render checks()}
                <div class="rounded-lg border bg-card p-4">
                    <h3 class="font-medium">Serving</h3>
                    <p class="mt-1">
                        {#if r.grouped}
                            {r.grouped} of {r.requests} requests shared
                            {r.batch_groups}
                            {r.batch_groups === 1 ? "batch" : "batches"}.
                        {:else}
                            No batched requests in this sample.
                        {/if}
                    </p>
                    {#if r.adaptive_supported}
                        <details class="mt-2 text-xs text-muted-foreground">
                            <summary class="cursor-pointer font-medium">
                                Adaptive batching headers
                            </summary>
                            <p class="mt-2">
                                For compatible requests, the first waits up to 2
                                ms. Close arrivals can wait up to 24 ms.
                            </p>
                            <pre
                                class="mt-2 overflow-x-auto rounded-md bg-muted p-3 text-xs text-foreground">{headers}</pre>
                        </details>
                    {/if}
                    <p class="mt-2 text-xs text-muted-foreground">
                        Latency covers completed requests after admission. Token
                        estimates exclude GPU leases and idle time.
                    </p>
                </div>
                <div class="rounded-lg border bg-card">
                    <div
                        class="flex flex-wrap items-center justify-between gap-2 p-4"
                    >
                        <div>
                            <h3 class="font-medium">
                                Needs attention · {r.flagged}
                            </h3>
                            <p class="mt-1 text-xs text-muted-foreground">
                                {r.trace_coverage} linked traces. Only approved answers
                                with evaluation permission count toward quality.
                            </p>
                        </div>
                        <div class="flex flex-wrap gap-2">
                            {#if r.next_review}
                                {@const id = r.next_review}
                                <Button
                                    variant="outline"
                                    onclick={() => openTrace(studio, { id })}
                                >
                                    Review next answer
                                </Button>
                            {/if}
                            {#if studio.workspace?.workspace_role !== "viewer"}
                                {#each Object.entries(r.approved_trace_ids) as [metric, ids] (metric)}
                                    <ActionButton
                                        action={() => preview(r, ids, metric)}
                                    >
                                        Preview training and evals · {ids.length}
                                        {metric === "json_match"
                                            ? "JSON"
                                            : "exact"}
                                    </ActionButton>
                                {/each}
                            {/if}
                        </div>
                    </div>
                    {#if r.duplicate_reviews}
                        <p class="border-t p-4 text-xs text-muted-foreground">
                            Skipped {r.duplicate_reviews} reviews with repeated inputs
                            when selecting examples for training.
                        </p>
                    {/if}
                    {#each r.attention as item (item.request_id)}
                        <div
                            class="flex flex-wrap items-center gap-x-3 gap-y-1 border-t px-4 py-2"
                        >
                            <Button
                                variant="link"
                                class="px-0 font-mono text-xs"
                                onclick={() =>
                                    openInferenceRequest(
                                        studio,
                                        item.request_id,
                                    )}
                            >
                                {item.request_id.slice(0, 8)}
                            </Button>
                            <span class="min-w-36 flex-1">
                                {item.reasons.map((k) => labels[k]).join(" · ")}
                            </span>
                            <span
                                class="text-xs text-muted-foreground tabular-nums"
                            >
                                {formatMs(item.elapsed_ms)}
                            </span>
                            {#if item.trace_id}
                                {@const id = item.trace_id}
                                <Button
                                    variant="outline"
                                    size="sm"
                                    onclick={() => openTrace(studio, { id })}
                                >
                                    View trace
                                </Button>
                            {/if}
                        </div>
                    {/each}
                    {#if r.flagged > r.attention.length}<p
                            class="border-t p-4 text-xs text-muted-foreground"
                        >
                            Showing {r.attention.length} requests. Errors and review
                            issues come first.
                        </p>{/if}
                </div>
            {/if}
        {/if}
    {/if}
</section>
