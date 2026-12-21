import { describe, expect, it } from "vitest";
import { checkDraft, type Summary } from "./budget.ts";
import { compareBudget, editableBudget } from "./confirmation.ts";

const project = (project: string, amount: string) => ({
    project,
    limit_usd: amount,
    available_usd: amount,
    held_usd: "0",
    recorded_usd: "0",
    over_limit_usd: "0",
    status: "ok" as const,
});

const saved: Summary = {
    revision: 8,
    reset_day: 31,
    limit_usd: "12.000000",
    storage_reserve_usd: "1.000000",
    archive_usd_per_gib_month: "0.00000001",
    available_usd: "11.000000",
    projects: [project("lab", "0.010000"), project("orders", "0.000000")],
    next_reset: "2027-01-31",
    period_start: "2026-12-31",
    held_usd: "0",
    recorded_usd: "0",
    usage: {},
};
describe("budget confirmation", () => {
    it("compares exact amounts by project, ignoring display precision and order", () => {
        const draft = editableBudget(saved);
        draft.limit_usd = "0012";
        draft.projects.reverse();
        draft.projects[1].limit_usd = "00.010";
        expect(compareBudget(3, draft, saved)).toEqual([]);
        draft.archive_usd_per_gib_month = "0.00000002";
        draft.projects[1].limit_usd = "0.010001";
        const diff = compareBudget(3, draft, saved);
        expect(diff.map((d) => [d.saved, d.draft])).toEqual([
            ["$0.00000001", "$0.00000002"],
            ["$0.01", "$0.010001"],
        ]);
    });
    it("distinguishes removing a cap from setting zero and keeps unselected changes", () => {
        const base = editableBudget(saved);
        const draft = {
            ...base,
            archive_usd_per_gib_month: null,
            reset_day: 20,
            projects: [base.projects[0]],
        };
        const diff = compareBudget(7, draft, saved);
        const edit = editableBudget(saved);
        const row = diff.find((d) => d.name === "Project · orders")!;
        expect([row.saved, row.draft]).toEqual(["$0.00", "No cap"]);
        row.apply(edit);
        expect(edit.projects.map((p) => p.project)).toEqual(["lab"]);
        expect(edit.reset_day).toBe(31);
        expect(edit.archive_usd_per_gib_month).toBe("0.00000001");
        expect(saved.projects.length).toBe(2);
    });
    it("rejects a stale confirmation, duplicate project or oversized combination", () => {
        const draft = editableBudget(saved);
        for (const revision of [7, 6, 9.5, Number.MAX_SAFE_INTEGER + 1])
            expect(() =>
                compareBudget(7, draft, { ...saved, revision }),
            ).toThrow();
        expect(() =>
            compareBudget(7, draft, {
                ...saved,
                projects: [saved.projects[0], saved.projects[0]],
            }),
        ).toThrow();
        draft.projects = Array.from({ length: 33 }, (_, i) => ({
            project: "p" + i,
            limit_usd: "0",
        }));
        expect(checkDraft(draft)).toContain("32");
    });
});
