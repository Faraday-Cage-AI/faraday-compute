import { expect, it } from "vitest";
import { endpoint } from "../environments/comparisons/testing/fixtures.ts";
import {
    blindPairs,
    results,
    checkReceipt,
    checkTrial,
    trialCandidate,
    type Trial,
    type Receipt,
} from "./reply-trials.ts";

const endpoints = ["alpha", "beta"].map((name) =>
    endpoint(
        name,
        { model_revision: "one" },
        {
            digest: name,
            enabled: true,
            credential_configured: true,
            budget: {
                digest: "budget",
                can_dispatch: true,
                available_usd: "1",
                config: { name: "review", reserve_per_request_usd: "0.01" },
            },
        },
    ),
);
const spec = {
    run_id: "trial",
    models: ["alpha", "beta"],
    prompts: ["first", "second"],
    evidence_kind: "synthetic" as const,
};
const plan: Trial = {
    id: "trial",
    mode: "tab",
    evidence_kind: "synthetic",
    approval_digest: "c".repeat(64),
    prompt_digests: ["1".repeat(64), "2".repeat(64)],
    max_tokens: 64,
    hold_usd: "0.040000",
    endpoints: spec.models.map((name) => ({
        name,
        digest: name,
        model: "fixture",
        revision: "one",
        destination: "http://localhost",
        data_policy: "synthetic",
        budget: "review",
        budget_digest: "budget",
        hold_usd: "0.01",
        personal_provider: null,
    })),
};
function receipt(position: number): Receipt {
    return {
        id: "trial",
        request_id: "uid-" + position,
        position,
        reply: "reply " + position,
        elapsed_ms: position + 1,
        estimated_token_cost_usd: 0.002,
    };
}

it("excludes non-direct, uncredentialed custom, trace-enabled and unfunded endpoints", () => {
    const e = endpoints[0];
    expect(trialCandidate(e)).toBe(true);
    for (const change of [
        { enabled: false },
        { credential_configured: false },
        { budget: null },
        { funded_requests: 0 },
        { config: { ...e.config, trace: { evidence_kind: "synthetic" } } },
    ]) {
        expect(trialCandidate({ ...e, ...change })).toBe(false);
    }
});
it("drops stale, misdirected and underquoted approvals before sending", () => {
    expect(() => checkTrial(plan, spec, endpoints)).not.toThrow();
    for (const change of [
        { id: "other" },
        { hold_usd: "0.01" },
        { max_tokens: 769 },
        { approval_digest: "test" },
        { prompt_digests: [] },
        { endpoints: [...plan.endpoints].reverse() },
        {
            endpoints: [
                plan.endpoints[0],
                { ...plan.endpoints[1], destination: "http://different" },
            ],
        },
    ]) {
        expect(() =>
            checkTrial({ ...plan, ...change }, spec, endpoints),
        ).toThrow();
    }
    for (const wrong of [
        { position: 2 },
        { id: "other" },
        { elapsed_ms: -1 },
        { reply: "  " },
        { estimated_token_cost_usd: NaN },
    ])
        expect(() =>
            checkReceipt(plan, 0, { ...receipt(0), ...wrong }),
        ).toThrow();
});

it("maps random sides back to each model and uses matched latency, including all returned costs", () => {
    const receipts = [0, 1, 2, 3, 4, 5, 6].map(receipt);
    receipts[0].reply = null;
    receipts[0].elapsed_ms = 999;
    receipts[1].estimated_token_cost_usd = null;
    const pairs = blindPairs(receipts);
    expect(pairs.map((p) => p.index)).toEqual([1, 2]);
    expect(() => results(receipts, pairs, ["both"])).toThrow();
    const summary = results(
        receipts,
        pairs,
        pairs.map((p) => (p.a === receipts[2 * p.index].reply ? "a" : "b")),
    );
    expect(summary).toEqual([
        {
            accepted: 2,
            count: 4,
            p50: 3,
            p95: 5,
            total: 0.008,
            perAccepted: 0.004,
        },
        {
            accepted: 0,
            count: 3,
            p50: 4,
            p95: 6,
            total: null,
            perAccepted: null,
        },
    ]);
});
