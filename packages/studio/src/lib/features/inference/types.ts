/** Request limits an endpoint enforces. */
export interface InferenceLimits {
    max_requests: number;
    max_concurrency: number;
    max_input_chars: number;
    max_output_tokens: number;
    timeout_seconds: number;
}

/** Operator-reviewed token prices. Estimates only, never a provider bill. */
export interface TokenPricing {
    input_usd_per_million: number;
    output_usd_per_million: number;
    cached_input_usd_per_million?: number | null;
    reviewed_on: string;
    source: string;
}

/** Trace capture of an endpoint: metadata only, or the consented content fields. */
export interface InferenceTracePolicy {
    consent?: {
        fields: string[];
        retention_days: number;
        policy: {
            rights_ref: string;
            approved_by: string;
            [key: string]: unknown;
        };
        [key: string]: unknown;
    } | null;
    [key: string]: unknown;
}

/** AWS IAM settings of a Bedrock or SageMaker endpoint. */
export interface InferenceAwsConfig {
    service?: "bedrock" | "sagemaker" | string;
    bedrock_api?: string;
    account_id?: string;
    region?: string;
    /** The required private VPC endpoint, or null for the regional endpoint. */
    private_route?: {
        vpc_id?: string;
        endpoint_id?: string;
        policy_sha256?: string;
        [key: string]: unknown;
    } | null;
    inference_profile?: {
        identifier?: string;
        destination_regions?: string[];
        [key: string]: unknown;
    } | null;
    [key: string]: unknown;
}

/** A registered endpoint's configuration (`InferenceEndpoint` in `inference_models.py`). */
export interface InferenceEndpointConfig {
    name: string;
    provider?: string;
    model?: string;
    base_url?: string;
    model_revision?: string;
    data_policy_ref?: string;
    limits?: InferenceLimits;
    pricing?: TokenPricing | null;
    trace?: InferenceTracePolicy | null;
    budget?: string | null;
    api_key_env?: string | null;
    aws?: InferenceAwsConfig | null;
    tool_calling?: "disabled" | "native" | string;
    [key: string]: unknown;
}

/** A shared USD allowance (`InferenceBudget` in `inference_budget.py`). */
export interface InferenceBudgetConfig {
    name: string;
    project: string;
    max_usd: string | number;
    reserve_per_request_usd: string | number;
    max_concurrency: number;
    approval_ref: string;
    [key: string]: unknown;
}

/** A budget with its live totals, as `BudgetLedger.summary` returns it. Amounts are USD strings. */
export interface InferenceBudget {
    config: InferenceBudgetConfig;
    digest?: string;
    enabled: boolean;
    held_usd: string;
    recorded_charges_usd: string;
    available_usd: string;
    over_limit_usd: string;
    requests: number;
    unknown_estimates: number;
    review_required: number;
    pending: number;
    can_dispatch: boolean;
    [key: string]: unknown;
}

/**
 * A registered endpoint as `/v1/inference/endpoints` returns it. `credential_configured`
 * is null for AWS IAM endpoints. Selecting a model name adds `alias`.
 */
export interface InferenceEndpoint {
    config: InferenceEndpointConfig;
    digest?: string;
    enabled?: boolean;
    budget?: InferenceBudget | null;
    requests_used?: number;
    pending?: number;
    requests_remaining?: number;
    funded_requests?: number;
    funding_limit?:
        "endpoint" | "shared" | "workspace" | "project" | "unavailable";
    monthly_available_usd?: string;
    credential_configured?: boolean | null;
    alias?: InferenceAlias;
    [key: string]: unknown;
}

/** Token usage a provider reported. Missing usage stays unknown. */
export interface InferenceUsage {
    prompt_tokens?: number;
    completion_tokens?: number;
    total_tokens?: number;
    [key: string]: unknown;
}

/** Request metadata from `/v1/inference/requests`. Conversation text is never stored. */
export interface InferenceRequestRecord {
    id: string;
    endpoint?: string;
    model?: string;
    status?: string;
    streaming?: boolean;
    elapsed_ms?: number | null;
    time_to_first_token_ms?: number | null;
    usage?: InferenceUsage | null;
    estimated_token_cost_usd?: number | null;
    finish_reason?: string | null;
    [key: string]: unknown;
}

/** A model name: one stable name pointing at a reviewed endpoint and budget version. */
export interface InferenceAlias {
    name: string;
    endpoint: string;
    project?: string;
    revision: number;
    enabled: boolean;
    digest?: string;
    endpoint_digest?: string;
    budget_digest?: string;
    blocker?: string | null;
    target?: InferenceEndpoint | null;
    rollout?: import("./access/releases.ts").Stage;
    at?: string;
    actor?: string;
    reason?: string;
    [key: string]: unknown;
}

export interface InferenceAliases {
    items: InferenceAlias[];
    errors: unknown[];
    next_cursor: unknown;
}

export interface InferenceMessage {
    role: "user" | "assistant";
    content: string;
    record?: InferenceRequestRecord | null;
    [key: string]: unknown;
}

/** The playground, setup and alias state. Conversation text stays in this tab. */
export interface InferenceState {
    /** "models" (the catalog) or "playground". */
    view: string;
    catalogQuery: string;
    model: string;
    messages: InferenceMessage[];
    draft: string;
    /** A chat request or stream is in flight. */
    pending: boolean;
    usagePending: boolean;
    usageError: string;
    /** Increments with each usage read, so an older read cannot overwrite a newer one. */
    readVersion: number;
    stream: boolean;
    controller: AbortController | null;
    partial: unknown;
    interrupted: unknown;
    stopRequested: boolean;
    error: string;
    requestId: string;
    sample: boolean;
    configuration: unknown;
    setupDraft: unknown;
    setupEditing: unknown;
    setupSave: unknown;
    setupRecord: unknown;
    /** AWS readiness results by endpoint name. */
    readiness: Record<string, unknown>;
    /** The endpoint whose AWS connection is being checked, or "". */
    checkingAws: string;
    accessPlan: unknown;
    aliasRecord: unknown;
    aliasDraft: unknown;
    aliasSaving: boolean;
    aliasHistory: unknown[];
}
