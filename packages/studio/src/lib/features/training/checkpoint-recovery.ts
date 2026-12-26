import type { ManagedRun, RecheckScore } from "./types.ts";

export function verifiedRecheck(
    parent: string,
    child: string | null,
    score?: RecheckScore,
) {
    if (
        !score ||
        typeof child !== "string" ||
        !/^[a-f0-9]{32}$/.test(child) ||
        child === parent ||
        score.run_id !== child ||
        !Number.isSafeInteger(score.max_tokens) ||
        score.max_tokens < 1 ||
        score.max_tokens > 8192 ||
        typeof score.gate_passed !== "boolean" ||
        !Number.isSafeInteger(score.total) ||
        score.total < 1 ||
        score.total > 1000 ||
        !Number.isSafeInteger(score.passed) ||
        score.passed < 0 ||
        score.passed > score.total
    )
        return null;
    return score;
}

export function capacityExport(run: Partial<ManagedRun>) {
    return (
        run.phase === "failed" &&
        !run.serving_from &&
        !run.evaluation_only &&
        run.progress?.provider_status === "capacity_unavailable" &&
        run.progress.artifact?.kind === "causal-lm" &&
        !run.progress.evaluation
    );
}

export function checkpointRecovery(run: ManagedRun) {
    const recovery = run.checkpoint_recovery;
    if (!recovery || recovery.parent_run_id !== run.id || !capacityExport(run))
        return null;
    if (recovery.state === "graded")
        return verifiedRecheck(
            run.id,
            recovery.evaluation_run_id,
            recovery.recheck_score,
        )
            ? recovery
            : null;
    if ("recheck_score" in recovery || "evaluation_run_id" in recovery)
        return null;
    const count = run.request?.serving_requests;
    return (recovery.state === "review_evaluation" && count === 0) ||
        (recovery.state === "review_retry" &&
            typeof count === "number" &&
            count > 0)
        ? recovery
        : null;
}
