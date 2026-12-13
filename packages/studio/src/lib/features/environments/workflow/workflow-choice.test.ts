import { expect, it } from "vitest";
import type { ManagedRun } from "#lib/features/training/types.ts";
import { environment } from "./testing/fixtures.ts";
import type { WorkflowEnvironment } from "./types.ts";
import { workflowChoice } from "./workflow-choice.ts";

const env = {
    ...environment("orders"),
    counts: { train: 40, dev: 10, test: 10 },
    evidence_kind: "synthetic",
    metric: "exact_match",
    files: { "test.tasks.jsonl": "test", "train.grpo.jsonl": "train" },
} satisfies WorkflowEnvironment;
function run(method: "grpo_env" | "sft_env", price = "0.100000", passed = 10) {
    const execution_contract = {
        engine: "harbor",
        version: "0.28.0",
        adapter_sha256: "adapter",
    };
    return {
        id: method,
        created_at: "2026-12-13T10:00:00Z",
        phase: "stopped",
        request: {
            name: "check",
            model: "demo",
            source: { kind: "environments", id: env.id },
            recipe: { method, lora_rank: 16 },
            evaluation: { max_tokens: 48 },
        },
        progress: {
            training: {
                method,
                steps: 32,
                base_model_sha256: "base",
                dataset_sha256: "train",
                chat_template_sha256: "template",
                evidence_kind: "synthetic",
            },
            artifact: { sha256: "artifact" },
            evaluation: {
                metric: "exact_match",
                execution_contract,
                total: 10,
                passed,
                min_score: 0.9,
                errors: 0,
                gate_passed: true,
                dataset_sha256: "test",
                latency_ms: { p50: 400, p95: 600.5 },
            },
        },
        compute_estimates: {
            training: { estimated_usd: price },
            serving: { estimated_usd: "100" },
        },
    } satisfies ManagedRun;
}
it("picks the lower training estimate per pass at equal quality, independent of order", () => {
    const sft = run("sft_env"),
        rl = run("grpo_env", "0.200000");
    for (const runs of [
        [sft, rl],
        [rl, sft],
    ]) {
        expect(workflowChoice(env, runs)?.pick).toMatchObject({
            run: sft,
            p95: 601,
            cost: 0.01,
        });
    }
    expect(
        workflowChoice(env, [sft, run("grpo_env", "0.080000")])?.pick?.method,
    ).toBe("grpo_env");
});
it("shows the trade-off and does not pick the cheaper run if it missed more orders", () => {
    expect(
        workflowChoice(env, [run("grpo_env"), run("sft_env", "0.045", 9)])
            ?.pick,
    ).toBeNull();
    expect(
        workflowChoice(env, [run("grpo_env"), run("sft_env", "0.090", 9)])?.pick
            ?.method,
    ).toBe("grpo_env");
});
it("keeps incomplete costs unknown and does not turn budget holds into cost", () => {
    for (const cost of ["0", "-1", "1e3", "", "NaN", "0.1234567"]) {
        const result = workflowChoice(env, [
            run("grpo_env", cost),
            run("sft_env"),
        ]);
        expect(result?.rows[1]?.cost).toBeNull();
        expect(result?.pick).toBeNull();
    }
});
it("excludes mismatched or unverified results, restarts and withdrawn sources", () => {
    const sft = run("sft_env");
    const rl = run("grpo_env");
    const evaluation = rl.progress.evaluation;
    const training = rl.progress.training;
    const attempts: ManagedRun[] = [
        { ...rl, phase: "serving" },
        { ...rl, serving_from: "other" },
        { ...rl, request: { ...rl.request, model: "different" } },
        {
            ...rl,
            progress: {
                ...rl.progress,
                training: { ...training, base_model_sha256: "different" },
            },
        },
        {
            ...rl,
            progress: {
                ...rl.progress,
                training: { ...training, chat_template_sha256: "" },
            },
        },
        {
            ...rl,
            progress: {
                ...rl.progress,
                training: { ...training, dataset_sha256: "other" },
            },
        },
        ...[
            { errors: 1 },
            { passed: 8 },
            { gate_passed: false },
            { total: 11 },
            { dataset_sha256: "dev" },
            { metric: "other" },
            { execution_contract: { engine: "harbor", version: "0.28.0" } },
        ].map((patch) => ({
            ...rl,
            progress: {
                ...rl.progress,
                evaluation: { ...evaluation, ...patch },
            },
        })),
    ];
    for (const candidate of attempts)
        expect(workflowChoice(env, [sft, candidate])?.rows).toHaveLength(1);
    expect(
        workflowChoice(
            {
                ...env,
                source_eligibility: { usable: false } as NonNullable<
                    WorkflowEnvironment["source_eligibility"]
                >,
            },
            [sft, rl],
        ),
    ).toBeUndefined();
});
it("compares the latest eligible attempts instead of cherry-picking the cheapest", () => {
    const earlier = run("grpo_env", "0.01");
    const later = {
        ...run("grpo_env", "0.30"),
        created_at: "2026-12-13T10:05:00Z",
    };
    expect(
        workflowChoice(env, [earlier, run("sft_env"), later])?.pick?.method,
    ).toBe("sft_env");
});
