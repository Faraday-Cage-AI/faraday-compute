import { expect, it } from "vitest";
import { ApiError } from "#lib/api/index.ts";
import { matchesSave, uncertainSave } from "./draft-save.ts";
import { savedDraft } from "./testing/draft-fixtures.ts";

it("only checks ambiguous failures, never a rejection or an unrelated error", () => {
    for (const status of [undefined, 408, 500, 502, 504])
        expect(uncertainSave(new ApiError("lost", { status }))).toBe(true);
    for (const status of [400, 401, 403, 404, 409, 422, 429])
        expect(uncertainSave(new ApiError("failed", { status }))).toBe(false);
    expect(
        uncertainSave(new ApiError("busy", { status: 503, notAccepted: true })),
    ).toBe(false);
    expect(uncertainSave(new Error("local error"))).toBe(false);
});

it("binds a confirmation to the workspace, ID, revision chain and all learning choices", () => {
    const base = savedDraft();
    const next = savedDraft({
        tenant: "synthetic",
        digest: "e".repeat(64),
        revision: base.revision + 1,
        previous_digest: base.digest,
    });
    const spec = {
        name: base.spec.name,
        method: base.spec.method,
        max_steps: base.spec.max_steps,
        model_choice: base.spec.model_choice ?? null,
        source: base.spec.source ?? null,
    };
    const matches = (overrides: Partial<typeof next>) =>
        matchesSave(
            { ...next, ...overrides },
            "synthetic",
            base.id,
            base,
            spec,
        );
    expect(matches({})).toBe(true);
    for (const change of [
        { tenant: "other" },
        { id: "other" },
        { revision: 4 },
        { previous_digest: "a".repeat(64) },
        { digest: base.digest },
        { digest: "" },
        { source: null },
        { source: { ...base.source!, id: "other" } },
    ])
        expect(matches(change)).toBe(false);
    for (const change of [
        { name: "other" },
        { method: "dpo" },
        { max_steps: 3 },
        { model_choice: "other" },
        { source: null },
        { source: { kind: "environments", id: base.source!.id } },
        { extra: "choice" },
    ])
        expect(matches({ spec: { ...next.spec, ...change } })).toBe(false);
});
