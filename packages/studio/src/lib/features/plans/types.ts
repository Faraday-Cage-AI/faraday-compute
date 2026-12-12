import type { AuditEvent } from "#lib/components/studio/event-list.svelte";

/** The workload a plan describes. */
export type PlanKind = "model" | "training" | "evaluation";

/** Saved plan states. Only a live observation shows what is running on the cluster. */
export type PlanStatus =
    | "draft"
    | "approved"
    | "applying"
    | "submitted"
    | "failed"
    | "deleting"
    | "deletion_requested"
    | "delete_failed";

/** The plan specification the API validated. Other fields depend on the kind. */
export interface PlanSpec {
    kind: PlanKind;
    name: string;
    tenant?: string;
    [key: string]: unknown;
}

/** A source trace behind the plan's data, with its review state. */
export interface SourceTrace {
    id: string;
    state: string;
}

/** Whether the plan's source data may still be used. Only `GET /v1/plans/{id}` has it. */
export interface SourceEligibility {
    state: "eligible" | "independent" | "blocked" | "unavailable";
    usable: boolean;
    reason: string;
    traces?: SourceTrace[];
    expires_at?: string | null;
}

/** Where a plan made from a learning draft came from. */
export interface PlanProvenance {
    learning_draft_id: string;
    learning_draft_digest?: string;
    revision: number;
    model_choice: string;
    source: {
        kind: string;
        id: string;
        name: string;
        file: string;
        sha256?: string;
        [key: string]: unknown;
    };
    verification: string;
    [key: string]: unknown;
}

/** A saved plan, as `GET /v1/plans` lists it. */
export interface Plan {
    id: string;
    created_at: string;
    namespace: string;
    target_context: string | null;
    spec: PlanSpec;
    manifests: Record<string, unknown>[];
    digest: string;
    /** The planned endpoint, for model plans. */
    endpoint: string | null;
    status: PlanStatus;
    provenance?: PlanProvenance | null;
    source_eligibility?: SourceEligibility | null;
}

/** What `GET /v1/plans/{id}/status` observed on the cluster. */
export interface PlanObservation {
    phase: string;
    observed_at?: string | null;
    plan_status?: string;
    [key: string]: unknown;
}

/** An evaluation plan's results from `GET /v1/plans/{id}/results`. */
export interface PlanResults {
    gate_passed: boolean;
    score: number;
    total: number;
    errors: number;
    [key: string]: unknown;
}

/** `GET /v1/plans/{id}/events`, oldest first. */
export type PlanEvents = AuditEvent[];

/** A volume a training job mounts, from the training inputs description. */
export interface TrainingInputVolume {
    role: string;
    pvc: string;
    path: string;
}

/** `GET /v1/plans/{id}/training-inputs`: how to stage a training plan's inputs locally. */
export interface TrainingInputs {
    plan_id: string;
    plan_digest: string;
    filename: string;
    source: {
        counts: { train: number; [key: string]: number };
        evidence_kind?: string;
        [key: string]: unknown;
    };
    training_bytes?: number;
    model_sha256: string | null;
    volumes: TrainingInputVolume[];
    [key: string]: unknown;
}
