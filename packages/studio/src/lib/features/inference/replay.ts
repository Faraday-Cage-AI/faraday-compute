import type { FunctionRow } from "./on-demand.ts";
export type Score = { correct: number; requests: number; unsafe: number };
export type Row = Score & {
    model: string;
    seconds: number;
    p50_ms: number;
    p95_ms: number;
    startup_s: number;
    fit_s: number;
    rps: number;
    busy_s: number;
    input_tokens: number;
    output_tokens: number;
    model_tokens: number;
    padded_tokens: number;
    cost_usd: number;
    warm_usd: number;
    revenue_usd: number;
    headroom_usd_per_paid_hour: number;
    cost_per_million: number | null;
    cost_per_million_model_inputs: number;
    required_rps: number | null;
    minimum_session_s: number | null;
    margin: number | null;
    accuracy: number;
    usd_per_1000_correct: number | null;
    tasks: Record<string, Score>;
};
export type Replay = {
    available: true;
    traffic: string;
    choices: string[];
    gpu: string;
    measured_hourly: number;
    hourly: number;
    receipts: string;
    rows: Row[];
    functions?: FunctionRow[];
    prices: {
        correct_only: boolean;
        session_s: number;
        other_hour: number;
        build_usd?: number;
        reference_input: number;
        reference_output: number;
    };
    overloaded: Record<string, string[]>;
    references: (Score & {
        model: string;
        usd: number;
        p50_ms: number;
        p95_ms: number;
    })[];
};
export const columns = {
    model: "Model",
    accuracy: "Exact",
    unsafe: "False positives",
    rps: "Req/s",
    p50_ms: "p50",
    p95_ms: "p95",
    usd_per_1000_correct: "$ / 1k correct",
    cost_per_million: "$ / 1M tokens",
    margin: "Margin",
};
export type Metric = keyof typeof columns;
export const fmt = (n: number | null, digits = 1) =>
    n === null
        ? "—"
        : n.toLocaleString("en-US", { maximumFractionDigits: digits });
export function label(value: string) {
    const named: Record<string, string> = {
        "final-32": "New holdout · 32 req/s",
        "short-wait-128": "10 ms batching · 128 req/s",
        "blind-32": "Development check · 32 req/s",
        "original-32": "Original orders · 32 req/s",
        "frontier-64": "Frontier match · 64 orders",
        "stress-512": "Stress test · 512 orders",
        "gpt-6-luna": "GPT-6 Luna",
        "claude-haiku-5-5": "Claude Haiku 5.5",
        release: "Order release",
        lookup: "Inventory lookup",
        available: "Available stock",
        quality: "Quality control",
        support: "Support SLA",
        build: "Build checks",
        freight: "Freight",
    };
    if (Object.hasOwn(named, value)) return named[value];
    const parts = value.split("-");
    const traffic: Record<string, string> = {
        boundary: "QA boundaries",
        orders: "Pooled orders",
        varied: "Seven tasks",
        mixed: "New holdout",
        rush: "Synchronized bursts",
    };
    if (Object.hasOwn(traffic, parts[0]))
        return traffic[parts[0]] + " · " + parts[1] + " req/s";
    return value
        .replace(/^qwen3-/, "Qwen3 ")
        .replace(/^luciole-/, "Luciole ")
        .replace(/(\d)b(?=-refit$|$)/, "$1B")
        .replace(/-refit$/, " refit");
}
export function sessionHint(seconds: number | null) {
    if (seconds === null)
        return "Even with startup covered, this request rate misses 70% margin.";
    if (!seconds)
        return "This request rate covers the target with no startup cost.";
    const duration = Math.ceil(seconds);
    const mins = Math.floor(duration / 60),
        secs = duration % 60;
    const parts = [
        mins ? fmt(mins, 0) + " min" : "",
        secs ? secs + " s" : "",
    ].filter(Boolean);
    return (
        "At this rate, serve for at least " +
        parts.join(" ") +
        " per start to reach 70% margin."
    );
}
export function display(row: Row, metric: Metric) {
    const n = row[metric];
    if (typeof n === "string") return label(n);
    if (n === null) return "—";
    if (metric === "accuracy" || metric === "margin")
        return fmt(n * 100, 2) + "%";
    if (metric === "p50_ms" || metric === "p95_ms") return fmt(n) + " ms";
    if (metric === "usd_per_1000_correct" || metric === "cost_per_million")
        return "$" + fmt(n, 6);
    return fmt(n);
}
export function sorted(rows: Row[], key: Metric, ascending: boolean) {
    return [...rows].sort((a, b) => {
        const x = a[key],
            y = b[key];
        if (x === null || y === null)
            return Number(x === null) - Number(y === null);
        const diff =
            typeof x === "number" && typeof y === "number"
                ? x - y
                : String(x).localeCompare(String(y), "en", { numeric: true });
        return (ascending ? 1 : -1) * diff;
    });
}
