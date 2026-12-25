import type { SourceEligibility } from "#lib/features/plans/types.ts";

export interface Workspace {
    workspace_name?: string;
    budget_notice_unavailable?: boolean;
    budget_alert?: {
        status: "near" | "exhausted";
        available_usd: string;
        project: string | null;
        next_reset: string;
        other_alerts?: number;
    };
    private_mcp_directory?: string;
    private_mcp_desktop?: boolean;
    synthetic_only?: boolean;
    eval_suites?: boolean;
    workspace_role?: "admin" | "operator" | "viewer";
    tenant: string;
    errors: unknown[];
    truncated?: boolean;
    inventory?: string;
    offset?: number;
    next_offset?: number | null;
    total?: number;
    artifacts?: Record<string, unknown>[];
    [key: string]: unknown;
}

export interface ConsoleLists {
    data: { project: string };
    environments: { tab: string; origin: string; status: string };
    evals: { tab: string };
}

/** The Data page tabs, by `studio.dataTab` value. */
export type DataTab = "snapshots" | "datasets";

interface TrainingVariants {
    added: number;
    source_dataset: string;
    recipe: string;
}

/** A source snapshot or dataset as `GET /v1/data/workspace` lists it. */
export interface DataArtifact {
    follow_ups_available?: boolean;
    reviewed_upload?: boolean;
    training_review?: {
        version: number;
        added: number;
        source_dataset: string;
    };
    training_variants?: TrainingVariants;
    id: string;
    kind: string;
    name?: string;
    project?: string;
    /** "erp_jsonl" or "erp_csv" for imported sources. */
    source_kind?: string | null;
    metric?: string | null;
    /** Train/dev/test counts for datasets, `{ records }` for snapshots. */
    counts?: Record<string, number>;
    evidence_kind?: string;
    /** SHA-256 by file name. */
    files?: Record<string, string>;
    [key: string]: unknown;
}

export interface DataPolicy {
    tenant?: string;
    project?: string;
    principals?: string[];
    allowed_uses?: string[];
    rights_ref?: string;
    approved_by?: string;
}

export interface ManifestSource {
    id?: string;
    name?: string;
    kind?: string;
    evidence_kind?: string;
    policy?: DataPolicy;
    [key: string]: unknown;
}

/** What `GET /v1/data/artifacts/{kind}/{id}` returns once the server verified it. */
export interface ArtifactManifest {
    follow_ups_available?: boolean;
    withdrawal_supported?: boolean;
    training_variants?: TrainingVariants & { approved_by?: string };
    id: string;
    kind: string;
    /** SHA-256 by file name, besides manifest.json. */
    files: Record<string, string>;
    evidence_kind?: string;
    record_count?: number;
    counts?: Record<string, number>;
    checks?: { group_overlap?: number; normalized_prompt_overlap?: number };
    split_method?: string;
    /** A snapshot's source. */
    source?: ManifestSource;
    /** A dataset's source snapshots. */
    sources?: ManifestSource[];
    policy?: DataPolicy;
    spec?: { name?: string; metric?: string; [key: string]: unknown };
    metric?: string;
    source_eligibility?: SourceEligibility | null;
    [key: string]: unknown;
}

export interface PreviewField {
    path: string;
    types: string[];
}

/** The mapping roles a snapshot preview can suggest a field for. */
export type MappingRole =
    "input_field" | "target_field" | "group_field" | "rejected_field";

/** What `GET /v1/data/snapshots/{id}/preview` returns. */
export interface SnapshotPreview {
    id: string;
    record_count?: number;
    sampled_records?: number;
    fields: PreviewField[];
    /** Up to 5 records, by field path. */
    sample: Record<string, string>[];
    suggestions: Partial<Record<MappingRole | "metric", string>>;
    note?: string;
}
