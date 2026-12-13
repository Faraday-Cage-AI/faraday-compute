import type { TrainedModel } from "../types.ts";

/** A trained model record, like the one the original Studio tests used. */
export function trainedModel(id = "a"): TrainedModel {
    return {
        id: id.repeat(32),
        name: `owned-${id}`,
        base_model: "tiny",
        method: "sft",
        kind: "causal-lm",
        phase: "stopped",
        source: { name: "approved-records", evidence_kind: "synthetic" },
        training: { steps: 80 },
        access: { allowed: true },
        serving: {
            available: false,
            state: "not_serving",
            model: `managed-${id.repeat(32)}`,
        },
        evaluation: { passed: 4, total: 4, gate_passed: true },
        model_sha256: "b".repeat(64),
        artifact_sha256: "c".repeat(64),
        updated_at: "2026-12-09",
        checked_at: "2026-12-09",
    };
}
