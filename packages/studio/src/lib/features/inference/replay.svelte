<script lang="ts">
    import Capacity from "./capacity.svelte";
    import TryHead from "./try-head.svelte";
    import OnDemand from "./on-demand.svelte";
    import { untrack } from "svelte";
    import { SvelteURLSearchParams } from "svelte/reactivity";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        columns,
        display,
        fmt,
        label,
        sorted,
        sessionHint,
        limitSummary,
        costHint,
        type Metric,
        type Replay,
    } from "./replay.ts";
    let { onavailable }: { onavailable: (ok: boolean) => void } = $props();
    const studio = useStudio();
    let report = $state<Replay | null>(null),
        busy = $state(false),
        error = $state(false);
    let traffic = $state(""),
        model = $state(""),
        metric = $state<Metric>("usd_per_1000_correct"),
        up = $state(true);
    let input = $state(0.1),
        output = $state(0.5),
        other = $state(0.25),
        minutes = $state(60),
        correctOnly = $state(true);
    let gpu = $state(false);
    let minimum = $state(99),
        p95Limit = $state(250);
    const showFunctions = $derived(!gpu && !!report?.functions?.length);
    let build = $state(0);
    let rate = $state<number | undefined>();
    const metrics = Object.keys(columns) as Metric[];
    const rows = $derived(sorted(report?.rows ?? [], metric, up));
    const selected = $derived(rows.find((x) => x.model === model) ?? rows[0]);
    const field =
        "bg-background rounded-md border border-input text-sm px-2 h-9 w-full";
    let token = 0;
    type Head = {
        archive: string;
        source: "aws_replay" | "local_candidate";
        model: string;
        method: "expanded" | "ensemble" | "direct";
    };
    let installed = $state<string[]>([]);
    let candidates = $state<Head[]>([]);
    type Answer = string | { sku: string; units: number }[];
    function describe(answer: Answer) {
        return typeof answer === "string"
            ? answer
            : answer.map((item) => item.sku + " × " + item.units).join(" · ");
    }
    async function predictBatch(
        archive: string,
        examples: Record<string, unknown>[],
    ) {
        const result = await studio.api<{
            archive: string;
            predictions: Answer[];
        }>("/v1/operator/inference-study/predict-batch", {
            method: "POST",
            body: JSON.stringify({ archive, examples }),
        });
        if (
            result.archive !== archive ||
            result.predictions.length !== examples.length
        )
            throw new Error("Batch changed");
        return result.predictions.map(describe);
    }
    async function predict(archive: string, example: Record<string, unknown>) {
        const result = await studio.api<{
            archive: string;
            prediction: Answer;
        }>("/v1/operator/inference-study/predict", {
            method: "POST",
            body: JSON.stringify({ archive, example }),
        });
        if (result.archive !== archive) throw new Error("Checkpoint changed");
        return describe(result.prediction);
    }
    function sort(m: Metric) {
        up = metric === m ? !up : !["accuracy", "margin", "rps"].includes(m);
        metric = m;
    }
    async function refresh(choice?: string, defaults = false) {
        const version = ++token;
        const epoch = studio.epoch;
        busy = true;
        error = false;
        try {
            const query = new SvelteURLSearchParams();
            if (!defaults) {
                const selection = choice || traffic;
                if (selection) query.set("traffic", selection);
                query.set("reference_input", String(input));
                query.set("reference_output", String(output));
                query.set("other_hour", String(other));
                if (report?.functions?.length)
                    query.set("build_usd", String(build));
                query.set("session_s", String(minutes * 60));
                query.set("correct_only", String(correctOnly));
                query.set("min_task_accuracy", String(minimum / 100));
                query.set("max_p95_ms", String(p95Limit));
                if (rate !== undefined) query.set("gpu_hour", String(rate));
            }
            const r = await studio.api<Replay | { available: false }>(
                "/v1/operator/inference-study/economics" +
                    (query.size ? "?" + query.toString() : ""),
            );
            const heads = r.available
                ? await studio
                      .api<Head[]>("/v1/operator/inference-study/heads")
                      .catch(() => [])
                : [];
            if (epoch !== studio.epoch || version !== token) return;
            installed = heads
                .filter((x) => x.source !== "local_candidate")
                .map((x) => x.archive);
            candidates = heads.filter((x) => x.source === "local_candidate");
            report = r.available ? r : null;
            onavailable(r.available);
            if (r.available) {
                const selectionChanged = traffic !== r.traffic;
                traffic = r.traffic;
                rate = r.hourly;
                input = r.prices.reference_input;
                output = r.prices.reference_output;
                other = r.prices.other_hour;
                build = r.prices.build_usd ?? 0;
                minutes = r.prices.session_s / 60;
                correctOnly = r.prices.correct_only;
                minimum = r.prices.min_task_accuracy * 100;
                p95Limit = r.prices.max_p95_ms;
                if (selectionChanged || !r.rows.some((x) => x.model === model))
                    model =
                        r.lowest_qualifying_model ??
                        sorted(r.rows, "usd_per_1000_correct", true)[0].model;
            }
        } catch {
            if (epoch === studio.epoch && version === token) error = true;
        } finally {
            if (version === token) busy = false;
        }
    }
    $effect(() => {
        const epoch = studio.epoch;
        if (studio.connected) untrack(() => void refresh(undefined, true));
        return () => {
            ++token;
            if (epoch !== studio.epoch) {
                report = null;
                gpu = false;
                model = "";
                error = false;
                onavailable(false);
            }
        };
    });
</script>

{#if error}
    <p role="alert" class="text-sm text-destructive">
        Couldn’t load this replay. Check the operator and pricing inputs.
        <button class="underline" onclick={() => void refresh(undefined, true)}>
            Reset
        </button>
    </p>
{/if}
{#if report && selected}
    <section
        class="rounded-xl border bg-card text-card-foreground"
        aria-label="Serving economics"
        aria-busy={busy}
    >
        <div
            class="flex flex-wrap items-center justify-between gap-3 px-5 pt-5 pb-3"
        >
            <div>
                <h2 class="text-lg font-semibold tracking-tight">
                    Serving economics
                </h2>
                <p class="mt-1 text-xs text-muted-foreground">
                    Synthetic replay · {showFunctions
                        ? "AWS us-east-1"
                        : report.gpu.toUpperCase() +
                          " · " +
                          fmt(selected.requests, 0) +
                          " requests"}
                </p>
            </div>
            {#if report.functions?.length}
                <div class="inline-flex gap-1 rounded-lg bg-muted p-1 text-xs">
                    <button
                        class="rounded-md px-3 py-2"
                        class:bg-background={!gpu}
                        aria-pressed={!gpu}
                        onclick={() => (gpu = false)}
                    >
                        On demand
                    </button>
                    <button
                        class="rounded-md px-3 py-2"
                        class:bg-background={gpu}
                        aria-pressed={gpu}
                        onclick={() => (gpu = true)}
                    >
                        Dedicated GPU
                    </button>
                </div>
            {/if}
            {#if !showFunctions}
                <label
                    class="flex items-center gap-2 text-xs text-muted-foreground"
                >
                    Traffic
                    <select
                        class={field + " text-foreground"}
                        disabled={busy}
                        value={traffic}
                        onchange={(e) => void refresh(e.currentTarget.value)}
                    >
                        {#each report.choices as t (t)}<option value={t}>
                                {label(t)}
                            </option>{/each}
                    </select>
                </label>
            {/if}
        </div>
        <div class="border-b px-5 pb-4 text-xs">
            <details>
                <summary class="cursor-pointer leading-relaxed">
                    <span class="font-medium">Edit assumptions</span>
                    <span class="text-muted-foreground">
                        · Half the reference price · {report.prices.correct_only
                            ? "Only correct answers billed"
                            : "All replies billed"}
                        · {"$" +
                            fmt(
                                (showFunctions ? 0 : report.hourly) +
                                    report.prices.other_hour,
                                4,
                            )}/h {showFunctions ? "overhead" : "total"}
                        · {fmt(report.prices.session_s / 60)} min
                    </span>
                </summary>
                <form
                    class="mt-3 grid gap-3 text-xs sm:grid-cols-3 lg:grid-cols-5"
                    onsubmit={(e) => {
                        e.preventDefault();
                        void refresh();
                    }}
                >
                    {#if showFunctions}
                        <label>
                            Build $/checkpoint<input
                                class={field}
                                type="number"
                                required
                                step="any"
                                min="0"
                                bind:value={build}
                            />
                        </label>
                    {:else}
                        <label>
                            GPU $/hour<input
                                class={field}
                                type="number"
                                required
                                step="any"
                                min=".000001"
                                bind:value={rate}
                            />
                        </label>
                    {/if}
                    <label>
                        Other $/hour<input
                            class={field}
                            type="number"
                            required
                            step="any"
                            min="0"
                            bind:value={other}
                        />
                    </label>
                    <label>
                        Serving minutes<input
                            class={field}
                            type="number"
                            required
                            min="0.01"
                            max="16000"
                            step="any"
                            bind:value={minutes}
                        />
                    </label>
                    <label>
                        Input $/1M<input
                            class={field}
                            type="number"
                            required
                            step="any"
                            min=".000001"
                            bind:value={input}
                        />
                    </label>
                    <label>
                        Output $/1M<input
                            class={field}
                            type="number"
                            required
                            step="any"
                            min=".000001"
                            bind:value={output}
                        />
                    </label>
                    {#if !showFunctions}
                        <label>
                            Min per task (%)<input
                                class={field}
                                type="number"
                                min="0"
                                max="100"
                                required
                                step="any"
                                bind:value={minimum}
                            />
                        </label>
                        <label>
                            Max p95 (ms)<input
                                class={field}
                                type="number"
                                min="0.000001"
                                max="1000000"
                                required
                                step="any"
                                bind:value={p95Limit}
                            />
                        </label>
                    {/if}
                    <div
                        class="col-span-full flex flex-wrap items-center gap-3"
                    >
                        <label class="flex items-center gap-2">
                            <input
                                type="checkbox"
                                bind:checked={correctOnly}
                            />Bill only correct answers
                        </label>
                        <Button type="submit" size="sm" disabled={busy}>
                            Recalculate
                        </Button>
                        <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            disabled={busy}
                            onclick={() => void refresh(undefined, true)}
                        >
                            Reset
                        </Button>
                    </div>
                </form>
            </details>
        </div>
        <Capacity prices={report.prices} load={(path) => studio.api(path)} />
        {#if showFunctions && report.functions}
            <OnDemand
                records={report.functions}
                {installed}
                {predict}
                {predictBatch}
                other={report.prices.other_hour}
                build={report.prices.build_usd ?? 0}
            />
        {:else}
            <div class="border-b px-4 py-3 text-sm">
                {#if report.lowest_qualifying_model}
                    <button
                        type="button"
                        class="font-medium text-primary hover:underline"
                        onclick={() =>
                            (model = report?.lowest_qualifying_model ?? "")}
                    >
                        {label(report.lowest_qualifying_model)}
                    </button>
                    has the lowest cost per correct answer within the limits.
                {:else}
                    <strong>No measured GPU run meets all limits.</strong>
                {/if}
                <div class="mt-1 text-xs text-muted-foreground">
                    70% margin · {fmt(
                        report.prices.min_task_accuracy * 100,
                        2,
                    )}% per task · No false positives · p95 ≤ {fmt(
                        report.prices.max_p95_ms,
                    )} ms
                </div>
            </div>
            <div class="overflow-x-auto">
                <table
                    class="w-full text-right text-xs whitespace-nowrap tabular-nums"
                >
                    <caption class="sr-only">
                        Serving costs and accuracy by model. Select a model for
                        details.
                    </caption>
                    <thead class="text-muted-foreground">
                        <tr>
                            {#each metrics as key (key)}
                                <th
                                    class="px-3 py-3 font-medium first:text-left"
                                    aria-sort={metric === key
                                        ? up
                                            ? "ascending"
                                            : "descending"
                                        : "none"}
                                >
                                    <button onclick={() => sort(key)}>
                                        {columns[key]}{metric === key
                                            ? up
                                                ? " ↑"
                                                : " ↓"
                                            : ""}
                                    </button>
                                </th>
                            {/each}
                        </tr>
                    </thead>
                    <tbody>
                        {#each rows as row (row.model)}
                            <tr
                                class="border-t"
                                class:bg-muted={row === selected}
                            >
                                {#each metrics as key (key)}
                                    <td class="px-3 py-3 first:text-left">
                                        {#if key === "model"}
                                            <button
                                                class="font-medium text-primary underline-offset-4 hover:underline"
                                                aria-pressed={selected === row}
                                                onclick={() =>
                                                    (model = row.model)}
                                            >
                                                {display(row, key)}
                                            </button>
                                        {:else if key === "margin"}
                                            <span
                                                class="rounded-md border bg-background px-2 py-1 font-semibold"
                                            >
                                                {display(row, key)}
                                            </span>
                                        {:else}{display(row, key)}{/if}
                                    </td>
                                {/each}
                            </tr>
                        {/each}
                    </tbody>
                </table>
            </div>
            <div class="flex flex-col gap-3 border-t p-4 text-sm">
                <div class="flex flex-wrap items-baseline gap-2">
                    <h3 class="font-semibold">{label(selected.model)}</h3>
                    <span>
                        {fmt(selected.correct, 0)} of {fmt(
                            selected.requests,
                            0,
                        )} correct
                    </span>
                    <span class="text-muted-foreground">
                        {#if selected.required_rps !== null}
                            · {fmt(selected.required_rps)} req/s needed at this mix
                            ·
                            {selected.limits_missed.length
                                ? "Missed " + limitSummary(selected)
                                : "Meets all limits"}
                        {:else}
                            · No billable answers{/if}
                    </span>
                </div>
                <div
                    class="grid gap-3 text-xs tabular-nums sm:grid-cols-2 lg:grid-cols-4"
                >
                    {#each [["Serving cost", "$" + fmt(selected.cost_usd, 6)], ["Revenue", "$" + fmt(selected.revenue_usd, 6)], ["Worker busy", fmt((100 * selected.busy_s) / selected.seconds) + "%"], ["Billed window", fmt(selected.seconds, 2) + " s"]] as item (item[0])}
                        <div>
                            <div class="text-muted-foreground">{item[0]}</div>
                            <div class="mt-1 text-base font-medium">
                                {item[1]}
                            </div>
                        </div>
                    {/each}
                </div>
                <div class="rounded-md border p-3 text-xs tabular-nums">
                    <div
                        class="flex flex-wrap items-center justify-between gap-1"
                    >
                        <strong>Cost breakdown</strong>
                        <span>
                            Budget ${fmt(selected.cost_limit_usd, 6)} · ${fmt(
                                selected.max_all_in_hourly,
                                4,
                            )}/h maximum
                        </span>
                    </div>
                    <div
                        class="my-2 flex h-2 overflow-hidden rounded-sm"
                        aria-hidden="true"
                    >
                        <div
                            class="bg-blue-600"
                            style:width={(100 * selected.busy_usd) /
                                selected.cost_usd +
                                "%"}
                        ></div>
                        <div
                            class="bg-amber-500"
                            style:width={(100 * selected.idle_usd) /
                                selected.cost_usd +
                                "%"}
                        ></div>
                        <div
                            class="bg-violet-500"
                            style:width={(100 * selected.startup_usd) /
                                selected.cost_usd +
                                "%"}
                        ></div>
                    </div>
                    <div class="flex flex-wrap gap-x-4 gap-y-1">
                        {#each [{ key: "Busy", cost: selected.busy_usd, color: "bg-blue-600" }, { key: "Waiting", cost: selected.idle_usd, color: "bg-amber-500" }, { key: "Startup", cost: selected.startup_usd, color: "bg-violet-500" }] as part (part.key)}
                            <span class="inline-flex items-center gap-1">
                                <span class={"size-2 rounded-sm " + part.color}
                                ></span>
                                {part.key} ${fmt(part.cost, 6)} ({fmt(
                                    (100 * part.cost) / selected.cost_usd,
                                )}%)
                            </span>
                        {/each}
                    </div>
                    <p class="mt-2 text-muted-foreground">
                        {costHint(selected)} Lowest task accuracy {fmt(
                            100 * selected.worst_task_accuracy,
                            2,
                        )}%.
                    </p>
                </div>
                {#if selected.required_rps !== null}
                    <p class="text-xs text-muted-foreground">
                        {sessionHint(selected.minimum_session_s)}
                        {#if selected.headroom_usd_per_paid_hour > 0}
                            Room for other costs at this session length · {fmt(
                                selected.headroom_usd_per_paid_hour,
                                4,
                            )} USD/hour
                        {/if}
                    </p>
                {/if}
                {#if report.overloaded[report.traffic]}
                    <p class="text-xs text-muted-foreground">
                        Queue exceeded 12 seconds on {label(report.traffic)} for {report.overloaded[
                            report.traffic
                        ]
                            .map(label)
                            .join(", ")}. This window stopped early and has no
                        margin estimate for those models.
                    </p>
                {/if}
                {#if report.references.length}
                    <div class="rounded-md border p-3 text-xs leading-relaxed">
                        <h4 class="mb-1 font-medium">
                            Previous API runs on these same orders
                        </h4>
                        {#each report.references as ref (ref.model)}
                            <div>
                                {label(ref.model)} · {ref.correct}/{ref.requests}
                                correct · {fmt(ref.p50_ms)} / {fmt(ref.p95_ms)} ms
                                p50/p95 · {"$" + fmt(ref.usd, 6)} total
                            </div>
                        {/each}
                        <p class="mt-1 text-muted-foreground">
                            API times include the network. Worker times start at
                            scheduled arrival and include queueing.
                        </p>
                    </div>
                {/if}
                <details class="text-xs">
                    <summary class="cursor-pointer font-medium">
                        Errors and token counts
                    </summary>
                    <ul class="my-2 grid gap-1 sm:grid-cols-2">
                        {#each Object.entries(selected.tasks) as [name, task] (name)}
                            <li>
                                {label(name)} · {task.correct}/{task.requests} correct
                                · {task.unsafe} false positives
                            </li>
                        {/each}
                    </ul>
                    <p class="leading-relaxed text-muted-foreground">
                        Visible text uses {fmt(selected.input_tokens, 0)} input and
                        {fmt(selected.output_tokens, 0)} output tokens (o200k_base).
                        The classifier processed {fmt(selected.model_tokens, 0)} input
                        tokens, {fmt(selected.padded_tokens, 0)} with padding. That
                        costs {"$" +
                            fmt(selected.cost_per_million_model_inputs, 5)} per million
                        unpadded model inputs. Loading and warmup took {fmt(
                            selected.startup_s,
                            2,
                        )} s from local weights. Fitting took {fmt(
                            selected.fit_s,
                            2,
                        )} s.
                    </p>
                </details>
                <p class="text-xs leading-relaxed text-muted-foreground">
                    Prices use {"$" + fmt(report.prices.reference_input, 4)} input
                    and
                    {"$" + fmt(report.prices.reference_output, 4)} output per million
                    visible tokens. Costs include quiet time and a share of startup.
                    Training and base downloads are separate. These structured tasks
                    use a LoRA classifier and formatted replies. Free-form generation
                    is untested here.
                </p>
            </div>
        {/if}
        {#if candidates.length}
            <div class="space-y-2 border-t pt-4">
                <h4 class="text-sm font-medium">Local candidates</h4>
                <p class="text-xs text-muted-foreground">
                    These versions have no AWS measurements. The results above
                    apply only to the recorded runs.
                </p>
                {#each candidates as candidate (candidate.archive)}
                    <TryHead
                        model={candidate.model}
                        archive={candidate.archive}
                        variant={candidate.method +
                            " · " +
                            candidate.archive.slice(0, 8)}
                        {predict}
                        {predictBatch}
                    />
                {/each}
            </div>
        {/if}
    </section>
{/if}
