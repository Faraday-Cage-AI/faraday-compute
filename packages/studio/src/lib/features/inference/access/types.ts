import type { InferenceAlias, InferenceEndpoint } from "../types.ts";

/** A change a person reviews before it is applied to a model name. */
export interface AliasDraft {
    name: string;
    action: "create" | "promote" | "rollback";
    /** The request body, pinning the target, its budget and, for changes, the previous version. */
    body: Record<string, unknown>;
    target: InferenceEndpoint;
    current: InferenceAlias | null;
}

/** One version of a model name, from `/v1/inference/aliases/{name}/events`. */
export interface AliasVersion {
    revision: number;
    endpoint: string;
    action: string;
    at?: string;
    reason?: string;
    endpoint_digest?: string;
    budget_digest?: string;
    [key: string]: unknown;
}

export interface AliasHistory {
    items: AliasVersion[];
    next_cursor?: number | string | null;
}

export interface AliasPage {
    items: InferenceAlias[];
    errors: unknown[];
    next_cursor?: string | null;
}

/** A model an application or teammate may call, pinned to the reviewed endpoint and budget. */
export interface ModelGrant {
    endpoint: string;
    digest?: string;
    budget_digest?: string;
}

/** Application or teammate access as `/v1/inference/credentials` returns it. */
export interface InferenceGrant {
    id: string;
    name: string;
    project: string;
    status: string;
    models: ModelGrant[];
    approval_ref: string;
    max_usd: string;
    expires_in_hours?: number;
    max_requests: number;
    requests_per_minute: number;
    max_concurrency: number;
    max_input_chars: number;
    max_output_tokens: number;
    member_email?: string;
    used: number;
    requests_remaining?: number;
    pending?: number;
    held_usd?: string;
    recorded_charges_usd?: string;
    available_usd: string;
    over_limit_usd?: string;
    created_at?: string;
    created_by?: string;
    expires_at: string;
    revoked_at?: string | null;
    last_used_at?: string | null;
    contracts?: unknown[];
    events?: unknown[];
    [key: string]: unknown;
}

/** Just-issued application access. The token is shown once and never stored. */
export interface IssuedInferenceGrant extends InferenceGrant {
    token: string;
}

export interface InferenceGrants {
    items: InferenceGrant[];
    errors: { id: string; error?: string }[];
}

/** Access a person reviews before it is created, kept in `studio.selected`. */
export interface GrantPreview {
    type: "inference-access-preview";
    body: Record<string, unknown>;
    endpoints: InferenceEndpoint[];
    member: boolean;
    issuing?: boolean;
    [key: string]: unknown;
}
