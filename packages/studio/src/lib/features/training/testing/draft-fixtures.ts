import type { DraftReadiness, DraftRecord } from "../drafts.ts";
import type { TrainingRecord } from "../records.ts";

/** A draft ID, a UUID as the server requires. */
export const draftId = "1ea4d4af-7001-4c3e-9d6b-0d5f3a2b9c11";

/** A saved draft with reviewed data and a model, ready for compute. */
export function savedDraft(overrides: Partial<DraftRecord> = {}): DraftRecord {
    return {
        id: draftId,
        digest: "d".repeat(64),
        revision: 2,
        created_at: "2026-12-09T01:00:00Z",
        updated_at: "2026-12-10T01:00:00Z",
        spec: {
            name: "support-learning",
            method: "sft",
            max_steps: 42,
            model_choice: "tiny",
            source: { kind: "datasets", id: "da7a5e70001" },
        },
        source: {
            id: "da7a5e70001",
            kind: "datasets",
            name: "support",
            evidence_kind: "synthetic",
            counts: { train: 12, dev: 3, test: 3 },
            file: "train.sft.jsonl",
            sha256: "5".repeat(64),
            policies: [{ project: "inventory" }],
        },
        missing: [],
        ready_for_setup: true,
        plan_id: null,
        status: "learning_draft",
        ...overrides,
    };
}

/** A readiness answer for `draft` with nothing blocking. */
export function readyFor(
    draft: Pick<DraftRecord, "digest">,
    overrides: Partial<DraftReadiness> = {},
): DraftReadiness {
    return {
        digest: draft.digest,
        ready: true,
        blockers: [],
        items: [],
        truncated: false,
        ...overrides,
    };
}

/** A recorded cloud run like the original Studio tests used. */
export function recordedRun(
    spec: Partial<TrainingRecord["spec"]> = {},
): TrainingRecord {
    return {
        id: "a".repeat(32),
        imported_at: "2026-12-11T18:02:00Z",
        imported_by: "operator@example.test",
        digest: "b".repeat(64),
        spec: {
            name: "synthetic-pilot",
            provider: "sagemaker",
            region: "us-east-1",
            provider_job_name: "synthetic-job",
            completed_at: "2026-12-11T18:00:00Z",
            observed_at: "2026-12-11T18:01:00Z",
            model: "synthetic/model",
            model_revision: "revision-1",
            method: "sft",
            adapter: "lora",
            evidence_kind: "synthetic",
            data_permission_ref: "Synthetic fixture only",
            task: "Synthetic label classification",
            training_dataset_sha256: "a".repeat(64),
            train_examples: 35,
            dev_examples: 13,
            test_examples: 12,
            optimizer_steps: 20,
            instance_type: "ml.g5.4xlarge",
            accelerator: "NVIDIA A10G",
            program_seconds: 130.5,
            elapsed_seconds: 1101.5,
            billable_seconds: 393,
            training_compute_estimate_usd: "0.221608",
            price_ref: "Synthetic fixture rate",
            artifact_sha256: "b".repeat(64),
            artifact_ref:
                "s3://example-private-bucket/runs/job/output/model.tar.gz",
            evaluation: {
                dataset_sha256: "c".repeat(64),
                metric: "exact_match",
                total: 12,
                baseline_passed: 11,
                trained_passed: 4,
            },
            hosting_attempts: 2,
            hosting_outcome: "capacity_unavailable",
            source_receipt_sha256: "d".repeat(64),
            ...spec,
        },
    };
}
