<script lang="ts">
    import Readers from "./readers.svelte";
    import DocumentReader from "./document-reader.svelte";
    import Capacity from "./capacity.svelte";
    import StudentCard from "./efficiency-student.svelte";
    import Replay from "./replay.svelte";
    import { untrack, tick } from "svelte";
    import Shortlist from "./shortlist.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        aggregate,
        columns,
        display,
        order,
        precision,
        presets,
        type Column,
        type FieldKernel,
        readerName,
        type Study,
        type Offer,
    } from "./efficiency.ts";
    const studio = useStudio();
    let hasReplay = $state(false);
    const path = "/v1/operator/inference-study";
    let study = $state<Study | null>(null),
        model = $state(""),
        bits = $state<keyof typeof precision>("native");
    let distill = $state(false);
    let calibrate = $state(false);
    let layers = $state<number | "all" | null>(null);
    let documentLayers = $state<number | FieldKernel | "deepGlossary" | null>(
        null,
    );
    let preset = $state("compare"),
        width = $state(32),
        repeats = $state(2);
    let problem = $state(""),
        sending = $state(false),
        reading = $state(false);
    let picker = $state<HTMLSelectElement>();
    let configure = $state(false);
    async function showResult(id: string) {
        chosen = id;
        await tick();
        picker?.focus({ preventScroll: true });
        picker?.scrollIntoView({ block: "center" });
    }
    let chosen = $state(""),
        sort = $state<Column>("good"),
        ascending = $state(true);
    let generation = 0;
    const runs = $derived(study?.runs ?? []);
    const hasResults = $derived(runs.some((run) => run.state === "completed"));
    let confirmJob = $state("");
    const offers = $derived(study?.offers ?? []);
    const waiting = $derived(
        offers.some((o) =>
            [
                "queued",
                "starting",
                "pending",
                "running",
                "stopping",
                "collecting",
            ].includes(o.state),
        ),
    );
    const busy = $derived(runs.find((r) => r.state === "running"));
    const active = $derived(runs.find((r) => r.id === chosen) ?? runs[0]);
    const rows = $derived(
        order(
            aggregate(chosen === "all" ? runs : active ? [active] : []),
            sort,
            ascending,
        ),
    );
    const visibleColumns = $derived(
        columns.filter(([key]) => {
            if (study?.can_extract && key === "errors") return false;
            if (key === "decoder")
                return rows.some((row) => row.decoder !== "Full vocabulary");
            if (key === "weakest")
                return rows.some((row) => row.weakest !== null);
            if (["adjustment", "fit", "fitCost"].includes(key))
                return rows.some((row) => row.fit !== null);
            return true;
        }),
    );
    const variants = $derived(
        precision[bits].flatMap((b) =>
            presets[preset].map((mode) => ({ mode, width, bits: b })),
        ),
    );
    const passCount = $derived(
        variants.length * repeats * (study?.can_calibrate && calibrate ? 2 : 1),
    );
    const field =
        "border-input bg-background h-9 w-full rounded-md border px-2 text-sm font-normal";
    async function refresh() {
        const ticket = ++generation,
            epoch = studio.epoch;
        reading = true;
        try {
            const next = await studio.api<Study>(path);
            if (ticket !== generation || epoch !== studio.epoch) return;
            if (next.available && !next.models.includes(model))
                model = next.models[0];
            if (study?.study !== next.study) {
                configure = false;
                if (next.can_extract) {
                    preset = "documents";
                    width = 8;
                    bits = "int4";
                    repeats = 1;
                } else if (preset === "documents" || preset === "operands") {
                    preset = "compare";
                }
                calibrate = next.single_token === true;
                layers = null;
                documentLayers = null;
                distill = false;
                chosen = "";
            }
            study = next;
            problem = "";
        } catch {
            if (ticket === generation)
                problem =
                    "Cannot read this study. Check the operator connection and installed files.";
        } finally {
            if (ticket === generation) reading = false;
        }
    }
    $effect(() => {
        const here = studio.epoch;
        if (studio.connected) untrack(() => void refresh());
        return () => {
            if (here !== studio.epoch) study = null;
            generation++;
        };
    });
    $effect(() => {
        if ((busy || waiting) && !reading && !sending) {
            const timer = setTimeout(() => void refresh(), 4000);
            return () => clearTimeout(timer);
        }
    });
    async function queue(item: Offer) {
        if (
            !study ||
            !(study.can_approve_sagemaker ?? study.can_run) ||
            sending ||
            reading ||
            item.state !== "ready"
        )
            return;
        if (confirmJob !== item.plan) {
            confirmJob = item.plan;
            return;
        }
        const epoch = studio.epoch;
        sending = true;
        try {
            await studio.post(path + "/sagemaker", {
                job: item.job,
                plan: item.plan,
                approved: true,
            });
            if (epoch !== studio.epoch) return;
            confirmJob = "";
            await refresh();
        } catch {
            if (epoch === studio.epoch)
                problem =
                    "Could not confirm this AWS job. Refresh to check its status.";
        } finally {
            sending = false;
        }
    }
    async function submit() {
        if (!study?.can_run || busy || sending || reading || !studio.connected)
            return;
        sending = true;
        const id = crypto.randomUUID(),
            epoch = studio.epoch;
        try {
            await studio.post(path, {
                id,
                study: study.study,
                model,
                variants,
                ...(study.can_extract &&
                preset === "operands" &&
                documentLayers !== null
                    ? documentLayers === "roles" ||
                      documentLayers === "expanded_roles" ||
                      documentLayers === "deepGlossary"
                        ? {
                              document_layers: 10,
                              field_kernel:
                                  documentLayers === "deepGlossary"
                                      ? "glossary"
                                      : documentLayers,
                          }
                        : typeof documentLayers === "string"
                          ? { document_layers: 1, field_kernel: documentLayers }
                          : { document_layers: documentLayers }
                    : {}),
                ...(study.can_classify && layers !== null
                    ? { classifier_layers: layers }
                    : {}),
                ...(study.can_calibrate && calibrate
                    ? { calibrate: true }
                    : {}),
                ...(study.can_calibrate &&
                calibrate &&
                layers === null &&
                study.can_distill &&
                distill
                    ? { distill: true }
                    : {}),
                repeats,
                approved: true,
            });
            if (epoch !== studio.epoch) return;
            chosen = id;
            configure = false;
            await refresh();
        } catch {
            if (epoch === studio.epoch)
                problem = "Could not confirm the run. Refresh before retrying.";
        } finally {
            sending = false;
        }
    }
    function change(key: Column) {
        ascending =
            sort === key
                ? !ascending
                : !["speed", "accuracy", "weakest", "reuse"].includes(key);
        sort = key;
    }
</script>

<div class="flex flex-col gap-4">
    {#if studio.connected && study?.available && hasResults}
        {#key studio.epoch}
            <Shortlist
                {study}
                load={(url) => studio.api(url)}
                select={showResult}
            />
        {/key}
    {/if}
    {#if studio.connected}<Replay onavailable={(ok) => (hasReplay = ok)} />{/if}
    {#if studio.connected && study?.student_capacity}
        {#key studio.epoch}
            <div class="rounded-lg border bg-card">
                <Capacity
                    classifiers
                    prices={{
                        reference_input: 0.1,
                        reference_output: 0.5,
                        other_hour: 0.25,
                    }}
                    load={(url) => studio.api(url)}
                />
            </div>
        {/key}
    {/if}
    {#if !hasReplay || study?.available}
        <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
                <h2 class="text-base font-semibold">
                    {hasResults ? "Runs" : "Inference benchmarks"}
                </h2>
                {#if study?.available}<p
                        class="mt-1 text-sm text-muted-foreground"
                    >
                        {#if !hasResults}{study.count.toLocaleString()} synthetic
                            cases ·
                        {/if}{study.max_tokens} output tokens max · Study {study.study.slice(
                            0,
                            8,
                        )}
                    </p>{/if}
            </div>
            <div class="flex flex-wrap items-center gap-2">
                {#if studio.connected && study?.available && study.can_run && hasResults && !busy}
                    <Button
                        class="rounded-full bg-foreground px-4 text-background hover:bg-foreground/85"
                        size="sm"
                        aria-expanded={configure}
                        aria-controls="local-settings"
                        onclick={() => (configure = !configure)}
                    >
                        {configure ? "Hide settings" : "New benchmark"}
                    </Button>
                {/if}
                {#if studio.connected}<Button
                        variant="ghost"
                        size="sm"
                        disabled={reading || sending}
                        onclick={() => void refresh()}
                    >
                        Refresh
                    </Button>{/if}
            </div>
        </div>
    {/if}
    {#if problem}<p class="text-sm text-destructive" role="alert">
            {problem}
        </p>{/if}
    {#if !studio.connected}
        <div>
            <Button onclick={() => studio.requireConnection()}>
                Connect to instance
            </Button>
        </div>
    {:else if study?.available}
        {#if study.can_run && busy}
            <div class="flex items-center gap-3 py-2 text-sm" role="status">
                <span
                    class="size-2 shrink-0 rounded-full bg-primary motion-safe:animate-pulse"
                ></span>
                <span class="min-w-0 wrap-anywhere">Running {busy.model}</span>
                <span class="ml-auto text-muted-foreground tabular-nums">
                    {busy.rows.length} of {busy.expected}
                    {busy.expected === 1 ? "pass" : "passes"} saved
                </span>
            </div>
        {:else if study.can_run}
            <div
                id="local-settings"
                hidden={hasResults && !configure}
                class="rounded-lg border bg-card p-4"
            >
                <div
                    class="grid grid-cols-2 gap-3 text-sm font-medium md:grid-cols-3 xl:grid-cols-5"
                >
                    <label class="space-y-1">
                        <span>Model</span><select
                            class={field}
                            bind:value={model}
                        >
                            {#each study.models as name (name)}<option
                                    value={name}
                                >
                                    {name}
                                </option>{/each}
                        </select>
                    </label>
                    <label class="space-y-1">
                        <span>Weights</span><select
                            class={field}
                            bind:value={bits}
                        >
                            <option value="native">Native 16-bit</option><option
                                value="int8"
                            >
                                8-bit
                            </option><option value="int4">4-bit</option><option
                                value="sweep"
                            >
                                Compare all
                            </option>
                        </select>
                    </label>
                    <label class="space-y-1">
                        <span>
                            {study.can_extract ? "Approach" : "KV cache"}
                        </span><select class={field} bind:value={preset}>
                            {#if study.can_extract}
                                <option value="documents">
                                    JSON vs. fields
                                </option>
                                <option value="operands">
                                    Train field extraction
                                </option>
                            {/if}
                            <option value="compare">
                                Compare three modes
                            </option><option value="instructions">
                                Compare repeated instructions
                            </option><option value="grouped">
                                Share repeated instructions
                            </option><option value="mixed">
                                Compare mixed lengths
                            </option><option value="compact">
                                Drop finished rows
                            </option><option value="adaptive">
                                Group by length and drop finished rows
                            </option><option value="decode">
                                Decode only
                            </option><option value="sorted">
                                Group by prefix and length
                            </option><option value="prefix">
                                Share exact prefix
                            </option><option value="off">Cache off</option>
                        </select>
                    </label>
                    <label class="space-y-1">
                        <span>Max batch</span><select
                            class={field}
                            bind:value={width}
                        >
                            {#each study.can_extract ? [1, 4, 8, 16] : [1, 4, 8, 16, 32, 64, 128] as n (n)}<option
                                    value={n}
                                >
                                    {n}
                                </option>{/each}
                        </select>
                    </label>
                    <label class="space-y-1">
                        <span>Repeats</span><select
                            class={field}
                            bind:value={repeats}
                        >
                            {#each [1, 2, 3, 4, 5] as n (n)}<option value={n}>
                                    {n}
                                </option>{/each}
                        </select>
                    </label>
                </div>
                {#if study.can_extract && preset === "operands"}
                    <label
                        class="mt-3 block max-w-sm space-y-1 text-sm font-medium"
                    >
                        <span>Decoder layers</span>
                        <select
                            class={field}
                            bind:value={documentLayers}
                            disabled={sending}
                        >
                            <option value={null}>All layers</option>
                            <option value="compact">Layer 1 · compact</option>
                            <option value="attention">
                                Layer 1 · attention only
                            </option>
                            <option value="phrases">Layer 1 · phrases</option>
                            {#if study.can_use_glossary}
                                <option value="glossary">
                                    Layer 1 · approved words
                                </option>
                                <option value="deepGlossary">
                                    10 layers · approved words
                                </option>
                                <option value="roles">
                                    10 layers · field roles
                                </option>
                                <option value="expanded_roles">
                                    10 layers · expanded field roles
                                </option>
                            {/if}
                            <option value="dictionary">
                                Layer 1 · expanded vocabulary
                            </option>
                            {#each [1, 3, 6, 15] as n (n)}
                                <option value={n}>Stop at layer {n}</option>
                            {/each}
                        </select>
                    </label>
                    {#if documentLayers === "expanded_roles"}
                        <p class="mt-2 text-sm text-muted-foreground">
                            Adds up to 8,192 words to the CPU reader. Your
                            glossary stays unchanged.
                        </p>
                    {:else if documentLayers === "roles"}
                        <p class="mt-2 text-sm text-muted-foreground">
                            Uses your field names to pair quantities like boxes
                            and units per box.
                        </p>
                    {:else if documentLayers === "glossary" || documentLayers === "deepGlossary"}
                        <p class="mt-2 text-sm text-muted-foreground">
                            Prepares the CPU reader with your glossary.
                        </p>
                    {:else if documentLayers === "dictionary"}
                        <p class="mt-2 text-sm text-muted-foreground">
                            Prepares up to 24,000 extra words for the CPU
                            reader.
                        </p>
                    {:else if documentLayers === "phrases"}
                        <p class="mt-2 text-sm text-muted-foreground">
                            Learn which words identify each quantity. The GPU
                            reads unfamiliar words. Try the same records on CPU
                            with the training vocabulary alone.
                        </p>
                    {:else if documentLayers === "compact"}
                        <p class="mt-2 text-sm text-muted-foreground">
                            Reads the full record once. Repeated words share
                            work within the batch. Compare with “Stop at layer
                            1” to check accuracy and speed.
                        </p>
                    {:else if documentLayers === "attention"}
                        <p class="mt-2 text-sm text-muted-foreground">
                            Stops before the first feed-forward network. Trains
                            new classifiers on the attention output. Check
                            accuracy on new words.
                        </p>
                    {/if}
                {/if}
                {#if study.can_extract && (preset === "documents" || preset === "operands")}
                    <p class="mt-3 text-sm text-muted-foreground">
                        Each answer needs the right ID, quantity and decision.
                    </p>
                {/if}
                {#if study.can_classify}
                    <div class="mt-4 flex flex-wrap items-end gap-x-4 gap-y-2">
                        <label class="space-y-1 text-sm font-medium">
                            <span>Output</span>
                            <select
                                class={field}
                                bind:value={layers}
                                disabled={sending}
                                onchange={() => {
                                    distill = false;
                                }}
                            >
                                <option value={null}>Full vocabulary</option>
                                <option value="all">
                                    Two labels · all layers
                                </option>
                                {#each [1, 2, 4, 8] as n (n)}
                                    <option value={n}>
                                        Two labels · first {n}
                                        {n === 1 ? "layer" : "layers"}
                                    </option>
                                {/each}
                            </select>
                        </label>
                        {#if layers !== null}
                            <p
                                class="max-w-lg pb-1 text-sm text-muted-foreground"
                            >
                                Each task allows two answers. {layers === "all"
                                    ? "All layers run."
                                    : "Later layers are skipped."}
                                Check the lowest task accuracy before comparing speed.
                            </p>
                        {/if}
                    </div>
                {/if}
                {#if study.can_calibrate}
                    <label class="mt-4 flex items-start gap-2 text-sm">
                        <input
                            type="checkbox"
                            class="mt-1 accent-primary"
                            bind:checked={calibrate}
                            onchange={() => {
                                distill = false;
                            }}
                            disabled={!!busy || sending || study.single_token}
                        />
                        <span>
                            <span class="font-medium">
                                {#if study.task_count}
                                    Compare calibration across {study.task_count}
                                    tasks
                                {:else}
                                    {study.category_calibration
                                        ? "Compare numeric and category calibration"
                                        : "Compare numeric calibration"}
                                {/if}
                            </span>
                            <span class="block text-muted-foreground">
                                {#if study.task_count}
                                    Each task uses its own examples. All share
                                    one model.
                                {:else if study.learn_cutoffs}
                                    Learn {study.category_calibration
                                        ? "a cutoff per category"
                                        : "a cutoff"}
                                    from training examples.
                                {:else}
                                    Fit on separate examples.
                                {/if}
                                {#if study.single_token}
                                    Both passes return one token. Only exact
                                    labels count.
                                {:else}
                                    Compare both models on the same test cases.
                                {/if}
                            </span>
                        </span>
                    </label>
                    {#if layers === null && calibrate && study.can_distill}
                        <label class="mt-3 flex items-start gap-2 text-sm">
                            <input
                                type="checkbox"
                                class="mt-1 accent-primary"
                                bind:checked={distill}
                                disabled={sending}
                            />
                            <span>
                                <span class="font-medium">
                                    Train a CPU classifier
                                </span>
                                <span class="block text-muted-foreground">
                                    Run one extra GPU pass per precision on
                                    separate examples. Test the classifier
                                    against the same held-out answers.
                                </span>
                            </span>
                        </label>
                    {/if}
                {/if}
                <div
                    class="mt-4 flex flex-wrap items-center justify-between gap-3"
                >
                    <p class="text-sm text-muted-foreground" aria-live="polite">
                        {passCount}
                        {passCount === 1 ? "pass" : "passes"}
                        · Local {study.backend === "metal" ? "Apple" : "CUDA"} GPU
                        · {study.hourly_usd === null
                            ? "No cost rate set"
                            : "$" + study.hourly_usd + "/hr"}
                    </p>
                    <Button
                        disabled={sending || reading || !model || !!problem}
                        onclick={() => void submit()}
                    >
                        {sending ? "Starting…" : "Run locally"}
                    </Button>
                </div>
            </div>
        {/if}
        {#if offers.length}
            <section class="divide-y rounded-lg border bg-card">
                <h3 class="px-4 py-3 text-sm font-medium">Prepared AWS runs</h3>
                {#each offers as item (item.job)}
                    <div
                        class="flex flex-wrap items-center justify-between gap-2 px-4 py-3 text-sm"
                    >
                        <div>
                            <strong class="font-medium">
                                {item.model} · {item.instance}
                            </strong>
                            <p class="mt-1 text-xs text-muted-foreground">
                                All precisions · {item.seconds / 60} min runtime limit
                                · ${(item.reserved_cents / 100).toFixed(2)} reserved
                            </p>
                        </div>
                        {#if item.state === "ready" && (study.can_approve_sagemaker ?? study.can_run)}
                            <div class="flex gap-2">
                                {#if confirmJob === item.plan}<Button
                                        variant="ghost"
                                        onclick={() => (confirmJob = "")}
                                    >
                                        Cancel
                                    </Button>{/if}
                                <Button
                                    disabled={sending || reading || !!problem}
                                    variant={confirmJob === item.plan
                                        ? "default"
                                        : "outline"}
                                    onclick={() => void queue(item)}
                                >
                                    {confirmJob === item.plan
                                        ? "Confirm AWS run"
                                        : "Run on AWS"}
                                </Button>
                            </div>
                        {:else}<span
                                class="font-medium capitalize"
                                role="status"
                            >
                                {item.state}
                            </span>{/if}
                    </div>
                {/each}
            </section>
        {/if}
        {#if study.can_extract}
            <Readers {runs} count={study.count} select={showResult} />
        {/if}
        {#if active}
            <div class="flex flex-wrap items-center justify-between gap-3">
                <label
                    class="flex max-w-full items-center gap-2 text-sm font-medium"
                >
                    Results
                    <select
                        class={field + " max-w-full min-w-0"}
                        bind:this={picker}
                        value={chosen || active.id}
                        onchange={(e) => (chosen = e.currentTarget.value)}
                    >
                        <option value="all">Compare all runs</option>
                        {#each runs as run (run.id)}
                            <option value={run.id}>
                                {run.model} · {#if run.document_layers}Fields · {run.field_kernel
                                        ? (run.document_layers === 1
                                              ? "Layer 1"
                                              : run.document_layers +
                                                " layers") +
                                          " · " +
                                          readerName(run.field_kernel)
                                        : run.document_layers === 1
                                          ? "Layer 1"
                                          : run.document_layers + " layers"} ·
                                {/if}{#if run.classifier_layers}Two labels · {run.classifier_layers ===
                                    "all"
                                        ? "all layers"
                                        : run.classifier_layers + "L"} ·
                                {/if}{run.rows[0]?.device ?? run.source} · {new Date(
                                    run.started,
                                ).toLocaleString()} · {run.state}
                            </option>
                        {/each}
                    </select>
                </label>
                {#if chosen !== "all" && active.job_usd != null}
                    <span class="text-sm text-muted-foreground tabular-nums">
                        AWS job ${active.job_usd.toFixed(4)} · {active.billable_seconds}
                        billed seconds
                    </span>
                {/if}
            </div>
            {#if chosen !== "all" && ["failed", "interrupted", "partial"].includes(active.state)}
                <p class="text-sm text-destructive" role="alert">
                    Run {active.state}. {active.failed_bits?.length
                        ? "Check " +
                          active.failed_bits.join(", ") +
                          "-bit support."
                        : ""} See the operator log before retrying.
                </p>
            {/if}
            {#if chosen !== "all" && active.state === "completed" && active.source === "local" && active.reader}
                {#key active.id}<DocumentReader
                        run={active.id}
                        reader={active.reader}
                        passes={active.rows}
                    />{/key}
            {/if}
            {#if chosen !== "all" && active.state === "completed" && active.source === "local" && active.cpu_control}
                {@const cpu = active.cpu_control}
                <section
                    class="mt-3 flex flex-wrap items-baseline gap-x-4 gap-y-1 rounded-md border bg-muted/30 px-4 py-3 text-sm tabular-nums"
                    aria-label="CPU comparison"
                >
                    <h3 class="font-medium">CPU baseline</h3>
                    <span>{cpu.correct}/{cpu.count} correct</span>
                    {#if cpu.worst_task_accuracy !== undefined}
                        <span>
                            Lowest task {(
                                100 * cpu.worst_task_accuracy
                            ).toFixed(1)}%
                        </span>
                    {/if}
                    <span>{(1000 * cpu.seconds).toFixed(2)} ms total</span>
                    <p class="basis-full text-muted-foreground">
                        Uses only the numeric cutoffs and most common training
                        label in each group. Time covers in-memory predictions.
                    </p>
                </section>
            {/if}
            {#if chosen !== "all" && active.state === "completed" && active.source === "local" && active.students}
                {#each active.students as student (active.id + "-" + student.bits + "-" + student.sha256)}
                    <StudentCard run={active.id} {student} />
                {/each}
            {/if}
            {#if rows.length}
                {#if rows.some((row) => row.fit !== null)}
                    <p class="py-2 text-sm text-muted-foreground">
                        The fit runs once per precision. Warm serving costs
                        exclude fitting and loading.
                    </p>
                {/if}
                <div
                    class="max-h-[56vh] overflow-auto rounded-lg border bg-card"
                >
                    <table
                        class="w-full text-sm whitespace-nowrap tabular-nums"
                    >
                        <caption class="sr-only">
                            Warm inference results. Sort by selecting a column.
                        </caption>
                        <thead class="sticky top-0 z-10 bg-muted">
                            <tr>
                                {#each visibleColumns as [key, title] (key)}
                                    <th
                                        class="text-right text-xs font-medium text-muted-foreground first:text-left"
                                        aria-sort={sort === key
                                            ? ascending
                                                ? "ascending"
                                                : "descending"
                                            : "none"}
                                    >
                                        <button
                                            class="px-3 py-3 font-medium hover:text-foreground"
                                            onclick={() => change(key)}
                                        >
                                            {study.can_extract && key === "mode"
                                                ? "Approach"
                                                : (study.single_token ||
                                                        study.can_extract) &&
                                                    key === "truncated"
                                                  ? "Invalid"
                                                  : title}{sort === key
                                                ? ascending
                                                    ? " ↑"
                                                    : " ↓"
                                                : ""}
                                        </button>
                                    </th>
                                {/each}
                            </tr>
                        </thead>
                        <tbody>
                            {#each rows as row (row.key)}
                                <tr class="border-t hover:bg-muted/50">
                                    {#each visibleColumns as [key] (key)}
                                        <td
                                            class={[
                                                "px-3 py-2.5 text-right first:text-left",
                                                key === "good" && "font-medium",
                                                key === "errors" &&
                                                    row.errors > 0 &&
                                                    "text-destructive",
                                                key === "truncated" &&
                                                    row.truncated > 0 &&
                                                    "text-destructive",
                                            ]}
                                        >
                                            {display(row, key)}
                                        </td>
                                    {/each}
                                </tr>
                            {/each}
                        </tbody>
                    </table>
                </div>
                <p class="text-xs leading-relaxed text-muted-foreground">
                    Warm GPU cost excludes startup, idle time and networking.
                    {#if study.can_extract}Field extraction returns structured
                        values without generating tokens. Check depth and
                        accuracy before choosing a faster setting. Invalid or
                        incomplete records count as errors.{:else}Accuracy
                        requires a complete, exact answer. False ship counts
                        orders released in error.{/if}
                </p>
                <details class="text-xs leading-relaxed text-muted-foreground">
                    <summary class="cursor-pointer font-medium text-foreground">
                        How to read these results
                    </summary>
                    <p>
                        Each row combines repeated passes within one run.
                        Latencies use batch time per case, excluding queueing.
                        P50 is the mean of pass medians. P95 is the slowest
                        pass’s 95th percentile. Rates use total time and total
                        requests. Token cost combines input and output. KV reuse
                        only counts exact input tokens skipped within a batch.
                        After stop shows the share of decoder row steps spent on
                        finished replies. It excludes prefill. Use tasks per
                        second and cost per correct answer to judge the effect.
                        Load includes model setup and any quantization. GiB
                        counts weights. Larger batches are offline tests. No
                        serving settings change.
                    </p>
                </details>
            {:else if busy}<p
                    class="text-sm text-muted-foreground"
                    role="status"
                >
                    Waiting for the first set of measurements…
                </p>{/if}
        {:else}<p class="text-sm text-muted-foreground">
                No benchmark runs yet.
            </p>{/if}
    {:else if study && !hasReplay}
        <div class="rounded-lg border p-5 text-sm text-muted-foreground">
            <h3 class="font-medium text-foreground">No benchmark study yet</h3>
            <p class="mt-1">
                Connect a study to compare latency, quality and cost.
            </p>
            <details class="mt-3 text-xs">
                <summary class="cursor-pointer font-medium text-foreground">
                    Operator setup
                </summary>
                <p class="mt-2">
                    Set <code>FARADAY_INFERENCE_STUDY</code> to a folder with a model,
                    synthetic prompts and reference answers.
                </p>
            </details>
        </div>
    {/if}
</div>
