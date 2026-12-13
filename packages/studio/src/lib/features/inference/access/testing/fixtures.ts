import type { InferenceAlias, InferenceEndpoint } from "../../types.ts";
import type { InferenceGrant, IssuedInferenceGrant } from "../types.ts";

export const endpoint = (
    overrides: Partial<InferenceEndpoint> = {},
): InferenceEndpoint => ({
    config: {
        name: "orders",
        model: "model",
        model_revision: "rev",
        base_url: "https://model.example/v1",
        data_policy_ref: "Approved",
        limits: {
            max_requests: 100,
            max_concurrency: 2,
            max_input_chars: 1000,
            max_output_tokens: 64,
            timeout_seconds: 10,
        },
    },
    digest: "a".repeat(64),
    enabled: true,
    credential_configured: true,
    requests_remaining: 10,
    pending: 0,
    budget: {
        config: {
            name: "shared",
            project: "factory",
            max_usd: "5",
            reserve_per_request_usd: "0.01",
            max_concurrency: 2,
            approval_ref: "Approved budget",
        },
        digest: "b".repeat(64),
        enabled: true,
        held_usd: "0",
        recorded_charges_usd: "0",
        available_usd: "1",
        over_limit_usd: "0",
        requests: 0,
        unknown_estimates: 0,
        review_required: 0,
        pending: 0,
        can_dispatch: true,
    },
    ...overrides,
});

export const alias = (
    overrides: Partial<InferenceAlias> = {},
): InferenceAlias => {
    const target = endpoint({
        config: { ...endpoint().config, name: "v1", model: "weights-v1" },
    });
    return {
        name: "orders",
        endpoint: "v1",
        project: "factory",
        revision: 1,
        digest: "c".repeat(64),
        endpoint_digest: target.digest,
        budget_digest: target.budget?.digest,
        enabled: true,
        target,
        blocker: null,
        reason: "Synthetic <review>",
        actor: "operator@example.com",
        at: "2026-12-01T10:00:00+00:00",
        ...overrides,
    };
};

export const grant = (
    overrides: Partial<InferenceGrant> = {},
): InferenceGrant => ({
    id: "4f1c0a3e-0000-4000-8000-000000000001",
    name: "orders-service",
    project: "factory",
    status: "active",
    models: [
        {
            endpoint: "orders",
            digest: "a".repeat(64),
            budget_digest: "b".repeat(64),
        },
    ],
    approval_ref: "Approved fixture",
    max_usd: "1.00",
    max_requests: 20,
    requests_per_minute: 10,
    max_concurrency: 1,
    max_input_chars: 16000,
    max_output_tokens: 8,
    used: 3,
    held_usd: "0.02",
    recorded_charges_usd: "0.05",
    available_usd: "0.93",
    expires_at: "2099-01-01T00:00:00+00:00",
    contracts: [
        { endpoint: "orders", destination: "https://model.example/v1" },
    ],
    events: [{ action: "issued", at: "2026-12-01T10:00:00+00:00" }],
    ...overrides,
});

/** A fake one-time secret; real secrets never appear in tests. */
export const secret = "fci_" + "s".repeat(40);

export const issued = (
    overrides: Partial<InferenceGrant> = {},
): IssuedInferenceGrant => ({ ...grant(overrides), token: secret });
