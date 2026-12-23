import { expect, it } from "vitest";
import { endpoint } from "../environments/comparisons/testing/fixtures.ts";
import {
    capacity,
    checkedDraft,
    draftModels,
    pendingPrompts,
    type Draft,
} from "./reply-drafts.ts";
import type { LabelRow } from "./upload-labels.ts";

const row: LabelRow = { prompt: "Refund request", group: "g", row: 5 };
const base = endpoint(
    "writer",
    {},
    {
        enabled: true,
        digest: "d".repeat(64),
        budget: {
            can_dispatch: true,
            digest: "b".repeat(64),
            available_usd: "0.000009",
            config: { reserve_per_request_usd: "0.000003" },
        },
    },
);

it("caps the review at distinct, undecided prompts without existing replies", () => {
    const input: LabelRow[] = [
        { ...row, row: 1, prompt: "Prior request" },
        row,
        { ...row, row: 6, prompt: " refund    request " },
        { ...row, row: 7, prompt: "prior request" },
        { ...row, row: 8, prompt: "Invoice" },
        { ...row, row: 9, prompt: "Invoice", replies: ["Yes", "No"] },
        ...Array.from({ length: 15 }, (_, i) => ({
            ...row,
            row: i + 10,
            prompt: "Question " + i,
        })),
    ];
    expect(pendingPrompts(input, 1).map((r) => r.row)).toEqual([
        5, 10, 11, 12, 13, 14, 15, 16, 17, 18,
    ]);
});

it("limits approvals to available funds, credentials and request capacity", () => {
    expect(capacity(base)).toBe(3);
    expect(
        capacity({ ...base, requests_remaining: 2, funded_requests: 1 }),
    ).toBe(1);
    expect(
        draftModels([
            { ...base, enabled: false },
            { ...base, credential_configured: false },
            { ...base, budget: null },
            { ...base, funded_requests: 0 },
            { ...base, budget: { ...base.budget!, can_dispatch: false } },
            { ...base, budget: { ...base.budget!, available_usd: "0.000002" } },
            {
                ...base,
                config: {
                    ...base.config,
                    trace: {
                        consent: {
                            fields: ["input"],
                            retention_days: 1,
                            policy: { rights_ref: "test", approved_by: "user" },
                        },
                    },
                },
            },
            base,
        ]),
    ).toEqual([base]);
});

it("rejects stale, private and identical replies before labeling", () => {
    const draft: Draft & { model_requests: number } = {
        request_id: "id",
        model: "writer",
        model_requests: 1,
        replies: ["A", "B"],
    };
    expect(checkedDraft(row, "writer", "id", draft).replies.sort()).toEqual([
        "A",
        "B",
    ]);
    for (const change of [
        { request_id: "stale" },
        { model_requests: 0 },
        { model: "other" },
    ])
        expect(() =>
            checkedDraft(row, "writer", "id", { ...draft, ...change }),
        ).toThrow();
    for (const other of [
        "  a ",
        "abc@example.net",
        "Authorization: example",
        "",
        "z".repeat(1001),
    ])
        expect(() =>
            checkedDraft(row, "writer", "id", {
                ...draft,
                replies: ["A", other],
            }),
        ).toThrow();
});

it("does not spend twice on requests the dataset will collapse together", () => {
    const rows = ["Straße", "STRASSE", "  straße ", "Hello"].map(
        (prompt, i) => ({ prompt, row: i + 1, group: null }),
    );
    expect(pendingPrompts(rows, 0).map((r) => r.prompt)).toEqual([
        "Straße",
        "Hello",
    ]);
    expect(pendingPrompts(rows, 1).map((r) => r.prompt)).toEqual(["Hello"]);
});
