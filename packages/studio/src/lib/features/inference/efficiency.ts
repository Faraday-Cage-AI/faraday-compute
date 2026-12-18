export const modes = {
    decode: "Decode KV",
    sorted: "Grouped + KV",
    prefix: "Shared prefix",
    compact: "Active rows",
    adaptive: "Length + active rows",
    grouped: "Repeated instructions",
    operands: "Field extraction",
    off: "Cache off",
};
export type Mode = keyof typeof modes;
export const precision = {
    native: [16],
    int8: [8],
    int4: [4],
    sweep: [16, 8, 4],
};
export const presets: Record<string, Mode[]> = {
    documents: ["grouped", "operands"],
    operands: ["operands"],
    compare: ["decode", "sorted", "prefix"],
    mixed: ["decode", "prefix", "compact", "adaptive"],
    compact: ["compact"],
    adaptive: ["adaptive"],
    instructions: ["adaptive", "grouped"],
    grouped: ["grouped"],
    decode: ["decode"],
    sorted: ["sorted"],
    prefix: ["prefix"],
    off: ["off"],
};
export type FieldKernel =
    | "compact"
    | "attention"
    | "phrases"
    | "dictionary"
    | "glossary"
    | "roles"
    | "expanded_roles";
export function readerName(kernel: FieldKernel) {
    if (kernel === "expanded_roles") return "expanded field roles";
    return kernel === "roles"
        ? "field roles"
        : kernel === "glossary"
          ? "approved words"
          : kernel;
}

type TaskBreakdown = Record<string, { correct: number; count: number }>;
export interface Reader {
    seconds: number;
    fit_s: number;
    count: number;
    correct: number;
    sha256: string;
    documents: TaskBreakdown;
    wording?: TaskBreakdown;
}
export interface Pass {
    documents?: TaskBreakdown;
    wording?: TaskBreakdown;
    calibrated?: boolean;
    document_layers?: number;
    field_kernel?: FieldKernel;
    classifier_layers?: number;
    total_layers?: number;
    label_count?: number;
    fit_s?: number;
    fit_examples?: number;
    fit_usd?: number | null;
    model: string;
    device: string;
    bits: number;
    width: number;
    mode: Mode;
    compute: string;
    repeat: number;
    load_s: number;
    weight_bytes: number;
    count: number;
    correct: number;
    false_ship: number;
    worst_task_accuracy?: number;
    truncated: number;
    seconds: number;
    p50_ms: number;
    p95_ms: number;
    hourly_usd: number | null;
    processed_tokens: number;
    encoded_words?: number;
    reused_words?: number;
    generated_tokens: number;
    decode_steps?: number;
    finished_steps?: number;
    reused_tokens: number;
    warm_usd: number | null;
}
export interface Student {
    bits: number;
    sha256: string;
    bytes: number;
    count: number;
    correct: number;
    false_ship: number;
    fields: string[];
    categories: string[];
    teacher_s: number;
    teacher_usd: number | null;
    teacher_examples: number;
    fit_s: number;
    cpu_s: number;
}
export interface Run {
    reader?: Reader;
    cpu_control?: {
        seconds: number;
        count: number;
        correct: number;
        worst_task_accuracy?: number;
        false_ship: number;
    };
    document_layers?: number;
    field_kernel?: FieldKernel;
    classifier_layers?: number | "all";
    distill?: boolean;
    students?: Student[];
    id: string;
    model: string;
    started: string;
    source: "local" | "aws";
    state: "running" | "failed" | "partial" | "completed" | "interrupted";
    failed_bits?: number[];
    expected?: number;
    job_usd?: number;
    billable_seconds?: number;
    rows: Pass[];
}
export interface Offer {
    job: string;
    plan: string;
    model: string;
    instance: string;
    seconds: number;
    reserved_cents: number;
    state: string;
}
export interface Study {
    offers?: Offer[];
    available: boolean;
    can_run: boolean;
    can_approve_sagemaker?: boolean;
    can_calibrate?: boolean;
    can_classify?: boolean;
    can_extract?: boolean;
    can_use_glossary?: boolean;
    category_calibration?: boolean;
    learn_cutoffs?: boolean;
    single_token?: boolean;
    task_count?: number;
    student_capacity?: boolean;
    can_distill?: boolean;
    study: string;
    count: number;
    backend: "metal" | "cuda";
    hourly_usd: number | null;
    models: string[];
    max_tokens: number;
    runs: Run[];
}

export function aggregate(runs: Run[]) {
    const groups = new Map<string, Pass[]>();
    for (const run of runs) {
        if (run.state !== "completed" && run.state !== "partial") continue;
        for (const row of run.rows) {
            const key = JSON.stringify([
                run.id,
                row.model,
                row.device,
                row.compute,
                row.bits,
                row.mode,
                row.width,
                row.hourly_usd,
                row.calibrated ?? false,
                row.document_layers,
                row.field_kernel,
                row.classifier_layers,
                row.total_layers,
                row.label_count,
            ]);
            const group = groups.get(key) ?? [];
            group.push(row);
            groups.set(key, group);
        }
    }
    return Array.from(groups, ([key, passes]) => {
        const first = passes[0];
        const sum = (get: (p: Pass) => number) =>
            passes.reduce((s, p) => s + get(p), 0);
        const correct = sum((p) => p.correct),
            rows = sum((p) => p.count);
        const spend = passes.every(
            (p) => p.hourly_usd != null && p.warm_usd != null && p.warm_usd > 0,
        )
            ? sum((p) => p.warm_usd ?? 0)
            : null;
        const steps = passes.every(
            (p) => p.decode_steps != null && p.finished_steps != null,
        )
            ? sum((p) => p.decode_steps ?? 0)
            : 0;
        const tokens = sum((p) => p.processed_tokens + p.generated_tokens);
        return {
            key,
            model: first.model,
            decoder:
                first.mode === "operands"
                    ? first.document_layers
                        ? "Fields · " +
                          first.document_layers +
                          "/" +
                          first.total_layers +
                          " layers" +
                          (first.field_kernel
                              ? " · " + readerName(first.field_kernel)
                              : "")
                        : "Fields + arithmetic"
                    : first.classifier_layers
                      ? "2 labels · " +
                        first.classifier_layers +
                        "/" +
                        first.total_layers +
                        " layers"
                      : "Full vocabulary",
            adjustment:
                first.mode === "operands"
                    ? "Trained"
                    : first.calibrated
                      ? "Calibrated"
                      : "Original",
            fit: first.fit_s ?? null,
            fitCost: first.fit_usd ?? null,
            device: first.device,
            repeats: passes.length,
            bits: first.bits,
            width: first.width,
            mode: first.mode,
            compute: first.compute,
            memory: first.weight_bytes / 2 ** 30,
            load: first.load_s,
            accuracy: (100 * correct) / rows,
            weakest: passes.every((p) => p.worst_task_accuracy != null)
                ? 100 *
                  Math.min(...passes.map((p) => p.worst_task_accuracy ?? 0))
                : null,
            correct: correct / passes.length,
            count: first.count,
            errors: sum((p) => p.false_ship) / passes.length,
            truncated: sum((p) => p.truncated) / passes.length,
            p50: sum((p) => p.p50_ms) / passes.length,
            p95: Math.max(...passes.map((p) => p.p95_ms)),
            speed: rows / sum((p) => p.seconds),
            price: spend === null ? null : (1000 * spend) / rows,
            good: spend === null || !correct ? null : (1000 * spend) / correct,
            million:
                spend === null || first.mode === "operands"
                    ? null
                    : (1e6 * spend) / tokens,
            waste: steps
                ? (100 * sum((p) => p.finished_steps ?? 0)) / steps
                : null,
            reuse:
                first.mode === "operands"
                    ? null
                    : (100 * sum((p) => p.reused_tokens)) /
                      sum((p) => p.processed_tokens),
        };
    });
}
export type Score = ReturnType<typeof aggregate>[number];
export const columns = [
    ["model", "Model"],
    ["decoder", "Output"],
    ["adjustment", "Scoring"],
    ["device", "GPU"],
    ["bits", "Bits"],
    ["mode", "Cache"],
    ["width", "Batch"],
    ["accuracy", "Accuracy"],
    ["weakest", "Lowest task accuracy"],
    ["errors", "False ship"],
    ["truncated", "Cut off"],
    ["good", "$/1k correct"],
    ["price", "$/1k"],
    ["speed", "Tasks/s"],
    ["p50", "P50 ms"],
    ["p95", "P95 ms"],
    ["million", "$/1M tokens"],
    ["reuse", "KV reuse"],
    ["waste", "After stop"],
    ["load", "Load s"],
    ["fit", "Fit s"],
    ["fitCost", "Fit cost"],
    ["memory", "GiB"],
    ["repeats", "Passes"],
] as const;
export type Column = (typeof columns)[number][0];
export function order(rows: Score[], by: Column, ascending: boolean) {
    return [...rows].sort((a, b) => {
        const x = a[by],
            y = b[by];
        if (x === y) return b.accuracy - a.accuracy || b.speed - a.speed;
        if (x === null || y === null) return x === null ? 1 : -1;
        return (x < y ? -1 : 1) * (ascending ? 1 : -1);
    });
}
export function display(row: Score, key: Column) {
    const value = row[key];
    if (value === null) return "—";
    if (key === "mode") return modes[row.mode];
    if (key === "bits" && value === 16)
        return row.compute === "bfloat16" ? "BF16" : "FP16";
    if (typeof value === "string") return value;
    if (
        key === "accuracy" ||
        key === "weakest" ||
        key === "reuse" ||
        key === "waste"
    )
        return value.toFixed(1) + "%";
    if (["price", "good", "million", "fitCost"].includes(key))
        return "$" + value.toFixed(5);
    return value.toLocaleString("en-US", { maximumFractionDigits: 2 });
}
