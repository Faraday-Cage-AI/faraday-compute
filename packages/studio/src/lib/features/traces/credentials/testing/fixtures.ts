import type {
    IssuedTraceCredential,
    TraceCapturePolicy,
    TraceCredential,
} from "../../types.ts";

export const capture = (
    overrides: Partial<TraceCapturePolicy> = {},
): TraceCapturePolicy => ({
    project: "synthetic",
    workflow: "shipment-review",
    source_kind: "code",
    source_ref: "order-service",
    evidence_kind: "synthetic",
    consent: null,
    ...overrides,
});

export const credential = (
    overrides: Partial<TraceCredential> = {},
): TraceCredential => ({
    id: "cred-0001",
    name: "order-service",
    tenant: "synthetic",
    status: "active",
    capture: capture(),
    used: 3,
    max_records: 1000,
    records_per_minute: 60,
    created_at: "2026-12-01T10:00:00+00:00",
    expires_at: "2026-12-02T10:00:00+00:00",
    created_by: "operator@example.com",
    last_used_at: null,
    events: [{ action: "issued", at: "2026-12-01T10:00:00+00:00" }],
    ...overrides,
});

/** A fake one-time secret; real secrets never appear in tests. */
export const secret = "fct_" + "s".repeat(40);

export const issued = (
    overrides: Partial<TraceCredential> = {},
): IssuedTraceCredential => ({ ...credential(overrides), token: secret });
