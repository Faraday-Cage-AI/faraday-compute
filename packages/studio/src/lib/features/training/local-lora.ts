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
};
export type Comparison = {
    base: Score;
    tuned: Score;
    train_seconds: number;
    adapter_sha256: string;
    rows: Order[];
    labels?: string[];
    unseen?: number;
};
export type Trial = {
    ready: boolean;
    can_predict?: boolean;
    coverage?: { label: string; train: number; dev: number }[];
    recipe: {
        dataset_id?: string;
        evidence_kind?: "customer" | "synthetic";
        audit_sha256?: string;
        split?: "dev";
        test_reserved?: number;
        label_count?: number;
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

export function breakdown(rows: Order[]) {
    return {
        Changed: rows.filter((x) => x.base !== x.tuned),
        Misses: rows.filter((x) => x.tuned !== x.expected),
        "False releases": rows.filter(
            (x) => x.tuned === "release" && x.expected === "hold",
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
