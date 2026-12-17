import { fmt } from "./replay.ts";
import type { Score } from "./replay.ts";

export type FunctionRow = Score & {
    model: string;
    method: "direct" | "ensemble" | "expanded";
    traffic: string;
    group: string;
    receipt: string;
    archive: string;
    checkpoints: number;
    direct_correct: number;
    calls: number;
    cold: number;
    throttles: number;
    failures: number;
    billed_ms: number;
    init_ms: number;
    compile_s: number;
    handler_p95_ms: number;
    p50_ms: number;
    p95_ms: number;
    rps: number;
    accuracy: number;
    variable_usd: number;
    requests_usd: number;
    duration_usd: number;
    transfer_usd: number;
    overhead_usd: number;
    build_usd: number;
    cost_usd: number;
    revenue_usd: number;
    cost_per_million: number | null;
    usd_per_1000_correct: number | null;
    required_throughput_ratio: number | null;
    margin: number | null;
    standalone_margin: number | null;
    max_other_hour: number;
    cost_limit_usd: number;
    required_rps: number | null;
    max_overhead_per_million_calls: number | null;
    meets_cost_target: boolean;
    tasks: Record<string, Score>;
};
export const stats = {
    model: "Checkpoint",
    checkpoints: "Active",
    accuracy: "Exact",
    unsafe: "False positives",
    p50_ms: "p50",
    p95_ms: "p95",
    usd_per_1000_correct: "$ / 1k correct",
    cost_per_million: "$ / 1M tokens",
    margin: "Margin",
};
export type Key = keyof typeof stats;

export function percent(value: number | null) {
    return value === null ? "—" : fmt(value * 100, 2) + "%";
}

export function show(row: FunctionRow, key: Exclude<Key, "model">) {
    const v = row[key];
    if (v === null) return "—";
    if (key === "accuracy" || key === "margin") return percent(v);
    if (key === "p50_ms" || key === "p95_ms") return fmt(v) + " ms";
    if (key.startsWith("cost") || key.startsWith("usd")) return "$" + fmt(v, 6);
    return fmt(v);
}

export function rank(data: FunctionRow[], key: Key, up: boolean) {
    return [...data].sort((a, b) => {
        const x = a[key],
            y = b[key];
        if (x === null || y === null)
            return Number(x === null) - Number(y === null);
        const diff =
            typeof x === "number" && typeof y === "number"
                ? x - y
                : String(x).localeCompare(String(y), "en", { numeric: true });
        return (up ? 1 : -1) * diff;
    });
}
export function preferred(data: FunctionRow[], receipt: string) {
    return (
        data.find((x) => x.receipt === receipt) ??
        data.find((x) => x.model.endsWith("-8b-refit") && x.checkpoints > 1) ??
        data.find((x) => x.model.endsWith("-8b-refit")) ??
        data[0]
    );
}
