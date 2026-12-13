import type { ManagedRun } from "#lib/features/training/types.ts";
import type { WorkflowEnvironment } from "./types.ts";

function result(env: WorkflowEnvironment, run: ManagedRun) {
    const req = run.request;
    const t = run.progress?.training,
        ev = run.progress?.evaluation,
        contract = ev?.execution_contract;
    const method = req?.recipe?.method;
    const price = run.compute_estimates?.training?.estimated_usd;
    const raw =
        typeof price === "string" && /^\d+(\.\d{1,6})?$/.test(price)
            ? Number(price)
            : NaN;
    const latency = ev?.latency_ms?.p95;
    const base = t?.base_model_sha256;
    const test = env.files?.["test.tasks.jsonl"],
        train = env.files?.["train.grpo.jsonl"];
    if (
        !req ||
        !ev ||
        !t ||
        run.serving_from ||
        run.phase !== "stopped" ||
        !run.progress?.artifact?.sha256 ||
        req.source?.kind !== "environments" ||
        req.source.id !== env.id ||
        (method !== "sft_env" && method !== "grpo_env") ||
        typeof base !== "string" ||
        !base ||
        !req.model ||
        typeof req.recipe.lora_rank !== "number" ||
        !Number.isSafeInteger(req.recipe.lora_rank) ||
        req.recipe.lora_rank <= 0 ||
        typeof t.chat_template_sha256 !== "string" ||
        !t.chat_template_sha256 ||
        t.method !== method ||
        typeof req.evaluation?.max_tokens !== "number" ||
        !Number.isSafeInteger(req.evaluation.max_tokens) ||
        req.evaluation.max_tokens <= 0 ||
        !env.evidence_kind ||
        !test ||
        !train ||
        t.dataset_sha256 !== train ||
        ev.dataset_sha256 !== test ||
        t.evidence_kind !== env.evidence_kind ||
        !env.metric ||
        ev.metric !== env.metric ||
        contract?.engine !== "harbor" ||
        !contract.version ||
        !("adapter_sha256" in contract) ||
        typeof contract.adapter_sha256 !== "string" ||
        !contract.adapter_sha256 ||
        !ev.gate_passed ||
        ev.errors !== 0 ||
        !Number.isSafeInteger(ev.total) ||
        ev.total !== env.counts.test ||
        !Number.isSafeInteger(ev.passed) ||
        ev.passed <= 0 ||
        ev.passed > ev.total ||
        typeof ev.min_score !== "number" ||
        !Number.isFinite(ev.min_score) ||
        ev.min_score < 0 ||
        ev.min_score > 1 ||
        ev.passed / ev.total < ev.min_score ||
        !run.created_at ||
        !Number.isFinite(Date.parse(run.created_at))
    )
        return;
    const comparable = JSON.stringify([
        base,
        req.model,
        req.recipe.lora_rank,
        t.chat_template_sha256,
        contract.version,
        contract.adapter_sha256,
        req.evaluation?.max_tokens,
        ev.min_score,
    ]);
    return {
        run,
        method,
        name: method === "sft_env" ? "Supervised LoRA" : "Workflow RL",
        passed: ev.passed,
        total: ev.total,
        comparable,
        cost: Number.isFinite(raw) && raw > 0 ? raw / ev.passed : null,
        p95:
            typeof latency === "number" &&
            Number.isFinite(latency) &&
            latency > 0
                ? Math.round(latency)
                : null,
        at: Date.parse(run.created_at),
    };
}

/** Only compare fully scored attempts at this exact task package. Session lifetime and
 * request holds must never stand in for the cost of training. */
export function workflowChoice(env: WorkflowEnvironment, runs: ManagedRun[]) {
    if (env.source_eligibility && env.source_eligibility.usable !== true)
        return;
    const scored = runs
        .flatMap((r) => result(env, r) ?? [])
        .sort((a, b) => b.at - a.at || b.run.id.localeCompare(a.run.id));
    const latest = scored[0];
    if (!latest) return;
    const other = scored.find(
        (x) => x.method !== latest.method && x.comparable === latest.comparable,
    );
    if (!other)
        return {
            rows: [latest],
            pick: null,
            reason: "One passing run. Check the saved weights before training again.",
        };
    const rows =
        latest.method === "sft_env" ? [latest, other] : [other, latest];
    const [sft, rl] = rows;
    if (sft.cost === null || rl.cost === null)
        return {
            rows,
            pick: null,
            reason: "Both runs need a training cost estimate to compare cost.",
        };
    const cheaper = sft.cost <= rl.cost ? sft : rl;
    if (
        sft.cost !== rl.cost &&
        cheaper.passed < Math.max(rl.passed, sft.passed)
    )
        return {
            rows,
            pick: null,
            reason: "The lower-cost run passed fewer tasks. Review the trade-off.",
        };
    if (sft.cost === rl.cost && sft.passed !== rl.passed)
        return {
            rows,
            pick: sft.passed > rl.passed ? sft : rl,
            reason: "More tasks passed at the same estimated cost per pass.",
        };
    if (sft.cost === rl.cost)
        return {
            rows,
            pick: sft,
            reason: "Same score and cost per pass. Supervised training needs no reward function.",
        };
    return {
        rows,
        pick: cheaper,
        reason:
            rl.passed === sft.passed
                ? "Same score at a lower estimated training cost per pass."
                : "More tasks passed at a lower estimated training cost per pass.",
    };
}
