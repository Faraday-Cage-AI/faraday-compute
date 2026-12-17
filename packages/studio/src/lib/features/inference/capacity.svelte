<script lang="ts">
    import { SvelteURLSearchParams } from "svelte/reactivity";
    import { fmt, label, type Replay } from "./replay.ts";
    type Slice = {
        requests: number;
        correct: number;
        p95_ms: number;
        failures: number;
        unsafe?: number;
    };
    type Measurement = {
        receipt: string;
        traffic: string;
        implementation: "before" | "direct";
        vcpu: number;
        target_rps: number;
        wait_ms: number;
        calls: number;
        effective_rps: number;
        requests: number;
        correct: number;
        p50_ms: number;
        worst_p95_ms: number;
        p99_ms: number;
        ready_s: number;
        cpu_s: number;
        throttled?: number;
        failures?: number;
        unsafe?: number;
        pressure?: {
            training_vcpu: number;
            max_in_flight: number;
            max_pending: number;
            peak_pending: number;
            rejected: number;
            withdrawn?: number;
        };
        compute_hour: number;
        network_hour: number;
        cost_hour: number;
        revenue_hour: number;
        max_reserve_hour: number;
        margin: number | null;
        margin_minutes?: number | null;
        cost_per_million_tokens: number | null;
        cost_per_1000_correct: number | null;
        passes: boolean;
        models: Record<string, Slice>;
        held_out?: Record<
            string,
            { bits: number; correct: number; count: number }
        >;
    };
    type Result =
        { available: false } | { available: true; windows: Measurement[] };
    let {
        prices,
        load,
        classifiers = false,
    }: {
        classifiers?: boolean;
        prices: Pick<
            Replay["prices"],
            "other_hour" | "reference_input" | "reference_output"
        >;
        load: (path: string) => Promise<Result>;
    } = $props();
    let duty = $state(100),
        status = $state("loading"),
        rows = $state<Measurement[]>([]),
        selection = $state("");
    let traffic = $state("");
    const names: Record<string, string> = {
        "seven-domains": "Seven tasks",
        original: "Original orders",
        compact: "Short requests",
    };
    const columns = {
        target_rps: "Req/s",
        vcpu: "vCPU",
        wait_ms: "Batch wait",
        worst_p95_ms: "Slowest p95",
        p99_ms: "p99",
        cost_per_1000_correct: "$ / 1k correct",
        margin: "Margin",
        margin_minutes: "Min for 70%",
    };
    type Metric = keyof typeof columns;
    const metrics = Object.keys(columns) as Metric[];
    let sort = $state<Metric>("cost_per_1000_correct"),
        up = $state(true);
    const sets = $derived([...new Set(rows.map((x) => x.traffic))]);
    const current = $derived(
        sets.includes(traffic)
            ? traffic
            : sets.includes("compact")
              ? "compact"
              : sets[0],
    );
    const windows = $derived(
        rows
            .filter((x) => x.traffic === current)
            .sort((a, b) => {
                const av = a[sort] ?? null,
                    bv = b[sort] ?? null;
                if (av === null || bv === null)
                    return Number(av === null) - Number(bv === null);
                return (av - bv) * (up ? 1 : -1);
            }),
    );
    const pressure = $derived(windows.some((w) => w.pressure));
    const failures = (w: Measurement) =>
        w.failures ??
        Object.values(w.models).reduce((n, t) => n + t.failures, 0);
    const unsafe = (w: Measurement) =>
        w.unsafe ??
        Object.values(w.models).reduce((n, t) => n + (t.unsafe ?? 0), 0);
    const selected = $derived(
        windows.find((x) => x.receipt === selection) ??
            windows.find((x) => x.passes && x.implementation === "direct") ??
            windows[0],
    );
    function value(row: Measurement, m: Metric) {
        const n = row[m];
        if (m === "margin_minutes" && n === null) return "Out of reach";
        if (n == null) return "—";
        if (m === "margin_minutes") return fmt(n, 0) + " min";
        if (m === "margin") return fmt(100 * n) + "%";
        if (m === "cost_per_1000_correct") return "$" + fmt(n, 6);
        if (m === "wait_ms" || m.endsWith("_ms")) return fmt(n) + " ms";
        return fmt(n, 2);
    }
    $effect(() => {
        let canceled = false;
        const q = new SvelteURLSearchParams({
            reference_input: String(prices.reference_input),
            reference_output: String(prices.reference_output),
            reserve_hour: String(prices.other_hour),
            duty: String(duty / 100),
        });
        if (classifiers) q.set("classifiers", "true");
        status = "loading";
        rows = [];
        load("/v1/operator/inference-study/capacity?" + q.toString())
            .then((r) => {
                if (canceled) return;
                if (r.available) rows = r.windows;
                status = "ready";
            })
            .catch(() => {
                if (!canceled) status = "error";
            });
        return () => {
            canceled = true;
        };
    });
</script>

{#if status === "error"}
    <p class="px-4 pb-3 text-sm text-muted-foreground">
        Capacity report unavailable. Check the installed report and its
        checksum.
    </p>
{:else if status === "loading" || selected}
    <details class="border-t p-4" data-capacity>
        <summary class="cursor-pointer text-sm font-semibold">
            {classifiers ? "Classifier costs" : "CPU capacity"}
            <span class="ml-2 font-normal text-muted-foreground">
                Local measurements · AWS cost estimate
            </span>
        </summary>
        <div class="mt-4 flex flex-wrap items-end gap-4 text-xs">
            <label>
                {classifiers ? "Teacher" : "Workload"}<select
                    class="mt-1 block rounded-md border bg-background p-2"
                    value={current}
                    onchange={(e) => {
                        traffic = e.currentTarget.value;
                        selection = "";
                    }}
                >
                    {#each sets as name (name)}<option value={name}>
                            {names[name] ?? name}
                        </option>{/each}
                </select>
            </label>
            <label>
                Traffic per paid hour<select
                    class="mt-1 block rounded-md border bg-background p-2"
                    bind:value={duty}
                >
                    {#each [100, 75, 50, 25, 10, 5, 1] as percent (percent)}<option
                            value={percent}
                        >
                            {fmt(percent * 0.6)} min ({percent}%)
                        </option>{/each}
                </select>
            </label>
            <p class="ml-auto pb-2 text-muted-foreground">
                Goal · 70% margin · 100% correct · p95 ≤ 50 ms per {classifiers
                    ? "task"
                    : "model"}
            </p>
        </div>
        {#if status === "loading"}<p class="mt-3 text-sm" role="status">
                Calculating…
            </p>
        {:else if selected}
            {@const x = selected}
            <div
                class="mt-4 grid grid-cols-2 gap-4 rounded-lg bg-muted/50 p-3 text-xs tabular-nums md:grid-cols-4"
            >
                {#each [["Cost / hour", "$" + fmt(x.cost_hour, 4)], ["Sales / hour", "$" + fmt(x.revenue_hour, 4)], ["Cost / 1M tokens", x.cost_per_million_tokens === null ? "—" : "$" + fmt(x.cost_per_million_tokens, 5)], ["Room for overhead / hour", x.max_reserve_hour < 0 ? "Short $" + fmt(-x.max_reserve_hour, 3) : "$" + fmt(x.max_reserve_hour, 3)]] as card (card[0])}
                    <div>
                        <span class="text-muted-foreground">
                            {card[0]}
                        </span><strong class="mt-1 block text-base">
                            {card[1]}
                        </strong>
                    </div>
                {/each}
            </div>
            <div class="mt-3 max-h-72 overflow-auto rounded-md border">
                <table
                    class="w-full text-left text-xs whitespace-nowrap tabular-nums"
                    aria-label="Measured CPU traffic"
                >
                    <thead class="sticky top-0 bg-muted">
                        <tr>
                            <th class="px-3 py-2">Run</th>
                            {#if pressure}
                                <th class="px-3 text-right">Training vCPU</th>
                                <th class="px-3 text-right">In flight limit</th>
                                <th class="px-3 text-right">Rejected</th>
                            {/if}
                            {#each metrics as key (key)}<th
                                    class="text-right"
                                    aria-sort={sort === key
                                        ? up
                                            ? "ascending"
                                            : "descending"
                                        : "none"}
                                >
                                    <button
                                        class="px-3 py-2"
                                        onclick={() => {
                                            up =
                                                key === sort
                                                    ? !up
                                                    : key !== "margin";
                                            sort = key;
                                        }}
                                    >
                                        {columns[key]}{key === sort
                                            ? up
                                                ? " ↑"
                                                : " ↓"
                                            : ""}
                                    </button>
                                </th>{/each}
                            <th class="px-3 text-right">Goal</th>
                        </tr>
                    </thead>
                    <tbody>
                        {#each windows as row (row.receipt)}
                            <tr
                                class="border-t"
                                class:bg-accent={x.receipt === row.receipt}
                            >
                                <td>
                                    <button
                                        class="px-3 py-2 font-medium underline underline-offset-4"
                                        aria-pressed={x.receipt === row.receipt}
                                        onclick={() =>
                                            (selection = row.receipt)}
                                    >
                                        {row.implementation === "before"
                                            ? "Before"
                                            : "Direct"} · {row.receipt.slice(
                                            0,
                                            5,
                                        )}
                                    </button>
                                </td>
                                {#if pressure}
                                    <td class="px-3 text-right">
                                        {row.pressure
                                            ? fmt(row.pressure.training_vcpu, 2)
                                            : "—"}
                                    </td>
                                    <td class="px-3 text-right">
                                        {row.pressure
                                            ? fmt(row.pressure.max_in_flight, 0)
                                            : "—"}
                                    </td>
                                    <td
                                        class="px-3 text-right"
                                        class:text-destructive={!!row.pressure
                                            ?.rejected}
                                    >
                                        {row.pressure
                                            ? fmt(row.pressure.rejected, 0)
                                            : "—"}
                                    </td>
                                {/if}
                                {#each metrics as key (key)}<td
                                        class="px-3 text-right"
                                    >
                                        {value(row, key)}
                                    </td>{/each}
                                <td class="px-3 text-right">
                                    {row.passes
                                        ? "Pass"
                                        : failures(row)
                                          ? "Failed"
                                          : unsafe(row)
                                            ? "Unsafe"
                                            : row.correct !== row.requests
                                              ? "Errors"
                                              : row.worst_p95_ms > 50
                                                ? "Slow"
                                                : row.held_out &&
                                                    Object.values(
                                                        row.held_out,
                                                    ).some(
                                                        (s) =>
                                                            s.correct !==
                                                            s.count,
                                                    )
                                                  ? "Held-out"
                                                  : "Cost"}
                                </td>
                            </tr>
                        {/each}
                    </tbody>
                </table>
            </div>
            <div
                class="mt-3 flex flex-wrap justify-between gap-1 text-xs text-muted-foreground"
            >
                <span>
                    {x.receipt.slice(0, 5)} · {fmt(x.correct, 0)} / {fmt(
                        x.requests,
                        0,
                    )} correct · {fmt(x.calls, 0)} HTTP calls · {fmt(x.cpu_s)} CPU
                    seconds
                </span>
                <span>
                    {fmt(x.effective_rps)} req/s averaged over the hour · p50 {fmt(
                        x.p50_ms,
                    )} ms
                </span>
            </div>
            {#if x.margin_minutes !== undefined}
                <p class="mt-2 text-xs text-muted-foreground">
                    {x.margin_minutes === null
                        ? "Serving margin stays below 70% even at 60 active minutes per hour."
                        : "70% serving margin needs " +
                          x.margin_minutes +
                          (x.margin_minutes === 1
                              ? " active minute"
                              : " active minutes") +
                          " per paid hour at this rate."}
                </p>
            {/if}
            {#if x.pressure || x.correct !== x.requests}
                <div
                    class="mt-3 flex flex-wrap gap-x-5 gap-y-1 rounded-md border px-3 py-2 text-xs"
                    aria-label="Delivery details"
                >
                    <strong>{fmt(failures(x), 0)} failed</strong>
                    <span>
                        {fmt(x.requests - x.correct - failures(x), 0)} wrong answers
                        · {fmt(unsafe(x), 0)} unsafe
                    </span>
                    {#if x.pressure}
                        <span>
                            {fmt(x.pressure.rejected, 0)} rejected before dispatch
                        </span>
                        {#if x.pressure.withdrawn}
                            <span>
                                {fmt(x.pressure.withdrawn, 0)} cancelled or expired
                                in queue
                            </span>
                        {/if}
                        <span>
                            Peak queue {fmt(x.pressure.peak_pending, 0)} / {fmt(
                                x.pressure.max_pending,
                                0,
                            )}
                        </span>
                        {#if x.throttled !== undefined}<span>
                                {fmt(x.throttled, 0)} CPU throttles
                            </span>{/if}
                    {/if}
                </div>
            {/if}
            <div class="mt-3 grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4">
                {#each Object.entries(x.models) as [name, m] (name)}
                    <div class="rounded-md border p-3">
                        <strong>{classifiers ? name : label(name)}</strong>
                        {#if x.held_out?.[name]}
                            {@const score = x.held_out[name]}
                            <p class="mt-1 text-muted-foreground">
                                {score.bits}-bit teacher · {score.correct} / {score.count}
                                held out
                            </p>
                        {/if}
                        <p class="mt-1 text-muted-foreground">
                            {fmt(m.correct, 0)} / {fmt(m.requests, 0)} · p95 {fmt(
                                m.p95_ms,
                            )} ms
                        </p>
                        {#if m.failures || m.unsafe}
                            <p class="mt-1">
                                {fmt(m.failures, 0)} failed · {fmt(
                                    m.unsafe ?? 0,
                                    0,
                                )} unsafe
                            </p>
                        {/if}
                    </div>
                {/each}
            </div>
            <p class="mt-3 text-xs leading-5 text-muted-foreground">
                {#if x.pressure}
                    Training vCPU is the requested load inside the shared CPU
                    limit. Each queue limits simultaneous HTTP requests.
                    Rejections count as failures.
                {/if}
                {#if classifiers}
                    Synthetic tasks served by CPU classifiers. Teacher names
                    show which model labeled the data. Reference rates are
                    {fmt(prices.reference_input, 2)} USD in and
                    {fmt(prices.reference_output, 2)} USD out per million tokens.
                {:else}
                    Compiled decisions from synthetic tasks.
                {/if}
                One local Arm container handled the traffic. The estimate pays for
                two replicas in Virginia, a load balancer, four IPv4 addresses, transfer,
                $0.01/hour for operations and ${fmt(prices.other_hour, 3)}/hour
                in extra overhead. Only correct replies earn half the reference
                rates on compact JSON tokens. Training, build and cold start are
                excluded.
            </p>
        {/if}
    </details>
{/if}
