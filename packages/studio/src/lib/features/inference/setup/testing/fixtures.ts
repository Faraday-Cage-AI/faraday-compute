import type { InferenceBudget } from "../../types.ts";
import type { SetupConfig, SetupRecord } from "../types.ts";

export const setupId = "2ab13cd2-18c8-41f4-9b46-ecfe65a9ea33";

/** A key-based custom endpoint, as the legacy setup tests used. */
export function customConfig(): SetupConfig {
    return {
        name: "orders",
        provider: "custom",
        base_url: "https://model.example/v1",
        model: "orders-v1",
        model_revision: "v1",
        api_key_env: "MODEL_KEY",
        data_policy_ref: "Synthetic only",
        temperature: null,
        trace: null,
        budget: null,
        limits: {
            max_requests: 2,
            max_concurrency: 1,
            max_input_chars: 1000,
            max_output_tokens: 64,
            timeout_seconds: 30,
        },
    };
}

/** A Bedrock Converse endpoint signed with the host's AWS identity. */
export function bedrockConfig(): SetupConfig {
    return {
        name: "claude-orders",
        provider: "bedrock",
        base_url: "https://bedrock-runtime.us-east-1.amazonaws.com",
        model: "anthropic.claude-sonnet-4-6",
        model_revision: "2026-01",
        api_key_env: null,
        data_policy_ref: "Synthetic only",
        temperature: 0,
        trace: null,
        budget: null,
        tool_calling: "disabled",
        aws: {
            service: "bedrock",
            bedrock_api: "converse",
            account_id: "123456789012",
            region: "us-east-1",
            private_route: null,
            inference_profile: null,
        },
        limits: {
            max_requests: 20,
            max_concurrency: 1,
            max_input_chars: 16000,
            max_output_tokens: 512,
            timeout_seconds: 30,
        },
    };
}

export function setupRecord(overrides: Partial<SetupRecord> = {}): SetupRecord {
    return {
        id: setupId,
        digest: "a".repeat(64),
        status: "draft",
        config: customConfig(),
        revision: 1,
        tenant: "synthetic",
        updated_at: "2026-12-10T10:00:00Z",
        receipt: null,
        budget: null,
        registration_blocker: null,
        ...overrides,
    };
}

export function setupBudget(): InferenceBudget {
    return {
        config: {
            name: "pilot",
            project: "synthetic",
            max_usd: "25.00",
            reserve_per_request_usd: "0.05",
            max_concurrency: 2,
            approval_ref: "finance-1",
        },
        enabled: true,
        held_usd: "0",
        recorded_charges_usd: "5",
        available_usd: "20",
        over_limit_usd: "0",
        requests: 3,
        unknown_estimates: 0,
        review_required: 0,
        pending: 0,
        can_dispatch: true,
    };
}
