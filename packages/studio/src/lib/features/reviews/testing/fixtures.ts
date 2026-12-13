import type { EvaluationReport } from "#lib/features/evaluations/types.ts";
import type { Harness } from "#lib/test/studio-harness.ts";
import type { Capability, Correction } from "../types.ts";

export const digest = "a".repeat(64);

export function correction(overrides: Partial<Correction> = {}): Correction {
    return {
        id: "c0ffee0001aa",
        status: "pending",
        created_at: "2026-12-01T10:00:00+00:00",
        digest,
        review: null,
        content: {
            workflow: "billing",
            lesson_key: "refund-policy",
            scope: { site: "plant-a" },
            input: "Can I get a refund after 40 days?",
            original_output: "Yes, always.",
            corrected_output: "Only within 30 days.",
            lesson: "Refunds are limited to 30 days.",
            reason: "Policy changed in 2026.",
            source_ref: "ticket-42",
            submitted_by: "Grace",
        },
        ...overrides,
    };
}

export function capability(overrides: Partial<Capability> = {}): Capability {
    return {
        id: "cab0000001bb",
        status: "draft",
        digest: "b".repeat(64),
        content: {
            name: "refund-rules",
            workflow: "billing",
            version: 2,
            created_at: "2026-12-02T10:00:00+00:00",
            lessons: [
                {
                    correction_id: "c0ffee0001aa",
                    key: "refund-policy",
                    scope: { site: "plant-a" },
                    lesson: "Refunds are limited to 30 days.",
                    reason: "Policy changed in 2026.",
                    source_ref: "ticket-42",
                    review: { reviewer: "Ada", decision: "approve" },
                },
            ],
        },
        ...overrides,
    };
}

export function report(
    overrides: Partial<EvaluationReport> = {},
): EvaluationReport {
    return {
        id: "f00d000001cc",
        capability_id: "cab0000001bb",
        created_at: "2026-12-03T10:00:00+00:00",
        targets: { base: {}, tuned: {} },
        evidence_kind: "customer",
        transport: "http",
        gate_passed: true,
        activation_eligible: true,
        ...overrides,
    };
}

/** The JSON body of the first call to `path` with `method`. */
export function sent(h: Harness, path: string, method = "POST"): unknown {
    const call = h.calls.find(
        (c) => c.path === path && (c.options.method ?? "GET") === method,
    );
    if (!call) throw new Error(`No ${method} ${path}`);
    return JSON.parse(String(call.options.body));
}

/** Whether `path` was requested with `method`. */
export function requested(h: Harness, path: string, method = "GET"): boolean {
    return h.calls.some(
        (c) => c.path === path && (c.options.method ?? "GET") === method,
    );
}
