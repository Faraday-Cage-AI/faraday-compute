import type { InferenceBudget } from "../types.ts";

/** An endpoint configuration as `/v1/inference/configuration` returns it, or as edited JSON. */
export interface SetupConfig {
    name: string;
    provider?: string;
    model?: string;
    model_revision?: string;
    base_url?: string;
    api_key_env?: string | null;
    region?: string | null;
    data_policy_ref?: string;
    budget?: string | null;
    temperature?: number | null;
    reasoning_effort?: string | null;
    completion_limit_parameter?: string | null;
    tool_calling?: string;
    chat_template_ref?: string | null;
    chat_template_sha256?: string | null;
    limits?: {
        max_requests: number;
        max_concurrency: number;
        max_input_chars: number;
        max_output_tokens: number;
        timeout_seconds: number;
        [key: string]: unknown;
    };
    pricing?: {
        input_usd_per_million: number;
        output_usd_per_million: number;
        cached_input_usd_per_million?: number | null;
        reviewed_on: string;
        source: string;
        [key: string]: unknown;
    } | null;
    trace?: {
        consent?: {
            fields: string[];
            retention_days: number;
            policy?: {
                rights_ref?: string;
                approved_by?: string;
                [key: string]: unknown;
            };
            [key: string]: unknown;
        } | null;
        source_kind?: string;
        source_ref?: string;
        [key: string]: unknown;
    } | null;
    aws?: {
        account_id?: string;
        region?: string;
        bedrock_api?: string;
        private_route?: {
            vpc_id?: string;
            endpoint_id?: string;
            policy_sha256?: string;
            [key: string]: unknown;
        } | null;
        inference_profile?: {
            identifier?: string;
            destination_regions?: string[];
            reviewed_sha256?: string;
            [key: string]: unknown;
        } | null;
        [key: string]: unknown;
    } | null;
    [key: string]: unknown;
}

/** A saved setup, as `/v1/inference/setups/{id}` returns it. */
export interface SetupRecord {
    id: string;
    digest: string;
    revision: number;
    /** "draft", "registered" or "withdrawn". */
    status: string;
    config: SetupConfig;
    tenant?: string;
    updated_at?: string;
    receipt?: unknown;
    budget?: InferenceBudget | null;
    registration_blocker?: string | null;
    [key: string]: unknown;
}

export interface SetupList {
    items: SetupRecord[];
    errors: unknown[];
}

export interface SetupEvent {
    action: string;
    at?: string;
    actor?: string;
    detail?: { digest?: string; [key: string]: unknown };
    [key: string]: unknown;
}

/**
 * A save under review. `id` and the body stay fixed for its retries, so a lost response
 * can be retried without saving twice. `expected_digest` pins the version being edited.
 */
export interface SetupSave {
    id: string;
    config: SetupConfig;
    expected_digest?: string;
    /** The last save's outcome is unknown. */
    uncertain?: boolean;
    /** The saved version changed meanwhile. */
    conflict?: boolean;
    saving?: boolean;
    /** Shown above the review, such as why the last save failed. */
    notice?: string;
}

/** Form values kept between openings, by field name. */
export type SetupDraft = Record<string, unknown>;

/** The setup part of `studio.inference`, typed. */
export interface SetupState {
    configuration: SetupConfig | null;
    setupDraft: SetupDraft | null;
    setupEditing: SetupRecord | null;
    setupSave: SetupSave | null;
    setupRecord: SetupRecord | null;
    accessPlan: unknown;
    pending: boolean;
}
