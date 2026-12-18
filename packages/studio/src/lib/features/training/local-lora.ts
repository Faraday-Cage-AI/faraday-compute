import { caseFold } from "unicode-case-folding";

export type LabelName = { label: string; name: string };

export function labelWarning(pairs?: LabelName[] | null) {
    if (!pairs) return "";
    const seen = new Set<string>();
    for (const pair of pairs) {
        const name = pair.name.trim();
        if (!name) return "Enter a short name for each training label.";
        if (new TextEncoder().encode(name).length > 32 || name.includes("<|"))
            return "Use plain names up to 32 UTF-8 bytes.";
        const key = caseFold(name.replace(/\s+/g, " "));
        if (seen.has(key)) return "Use a different name for each label.";
        seen.add(key);
    }
    return "";
}

export function sameLabels(a?: LabelName[] | null, b?: LabelName[] | null) {
    if (!a || !b) return !a && !b;
    return (
        a.length === b.length &&
        a.every(({ label, name }) =>
            b.some((pair) => pair.label === label && pair.name === name),
        )
    );
}

type Score = {
    correct: number;
    false_releases: number;
    p50_ms: number;
    p95_ms: number;
};
type Order = {
    order: string;
    expected: string;
    base: string | null;
    tuned: string | null;
    base_ms: number;
    tuned_ms: number;
    previous?: string | null;
    previous_ms?: number;
};
export type Comparison = {
    review_qa?: number[];
    base: Score;
    tuned: Score;
    train_seconds: number;
    adapter_sha256: string;
    rows: Order[];
    previous?: {
        review_qa?: number[];
        run_id: string;
        adapter_sha256: string;
        recipe_sha256: string;
        named: boolean;
        tuned: Score;
        fixed: number;
        regressions: number;
    };
    labels?: string[];
    unseen?: number;
};
export type Trial = {
    can_calculate_balance?: boolean;
    result_balance?: boolean;
    earlier_balance?: boolean;
    review?: {
        active_id: string;
        alternative_id: string | null;
        sha256: string;
    };
    earlier_names?: LabelName[];
    ready: boolean;
    can_predict?: boolean;
    label_names?: LabelName[];
    coverage?: { label: string; train: number; dev: number }[];
    recipe: {
        order_balance?: "v1";
        dataset_id?: string;
        evidence_kind?: "customer" | "synthetic";
        audit_sha256?: string;
        split?: "dev";
        test_reserved?: number;
        label_count?: number;
        label_names_sha256?: string;
        added_examples?: {
            count: number;
            examples_sha256: string;
            index_sha256: string;
        };
        train: number;
        cases: number;
        steps: number;
        rank: number;
        epochs: number;
        max_seconds: number;
    };
    sample: [string, string][];
    recipe_sha256: string;
    attempt: {
        run_id: string;
        started_at: string;
        seconds: number;
        status:
            | "running"
            | "completed"
            | "stopped"
            | "interrupted"
            | "timed_out"
            | "failed";
    } | null;
    progress: {
        phase: "loading" | "training" | "baseline" | "checking";
        completed: number;
    } | null;
    result_id: string | null;
    result: Comparison | null;
};

export function trialProgress({ progress, recipe }: Trial) {
    if (!progress || progress.phase === "loading")
        return { caption: "Loading Qwen3-4B", value: 0 };
    const phases = {
        training: ["Training LoRA", recipe.steps, 0],
        baseline: ["Checking the base model", recipe.cases, recipe.steps],
        checking: [
            "Checking the saved adapter",
            recipe.cases,
            recipe.steps + recipe.cases,
        ],
    } as const;
    const [title, size, before] = phases[progress.phase];
    return {
        caption: title + " · " + progress.completed + " / " + size,
        value:
            ((before + progress.completed) /
                (recipe.steps + 2 * recipe.cases)) *
            100,
    };
}

export function validReview(rows: unknown, count: number) {
    return (
        rows === undefined ||
        (Array.isArray(rows) &&
            rows.every(
                (n, i) =>
                    Number.isInteger(n) && n > (rows[i - 1] ?? 0) && n <= count,
            ))
    );
}

export function isRelease(label: string | null) {
    return label === "ship" || label === "release";
}

export function breakdown(rows: Order[]) {
    return {
        Changed: rows.filter((x) => x.base !== x.tuned),
        Misses: rows.filter((x) => x.tuned !== x.expected),
        "False releases": rows.filter(
            (x) => isRelease(x.tuned) && x.expected === "hold",
        ),
        Regressions: rows.filter(
            (x) => x.tuned !== x.expected && x.base === x.expected,
        ),
        Fixed: rows.filter(
            (x) => x.tuned === x.expected && x.base !== x.expected,
        ),
        All: rows,
    };
}
