import { describe, expect, it } from "vitest";
import {
    readChecks,
    verifyChecks,
    reviewOrder,
    appendCorrections,
    wrongDecisions,
    wrongFor,
} from "./trial-checks.ts";

describe("fresh prediction checks", () => {
    it("surfaces new errors first without reordering saved cases", () => {
        const rows = [
            [false, true],
            [true, true],
            [true, false],
            [false, false],
            [true, false],
        ].map(([baseline_correct, candidate_correct], i) => ({
            baseline_correct,
            candidate_correct,
            i,
        }));
        expect(reviewOrder(rows).map((r) => r.i)).toEqual([2, 4, 3, 0, 1]);
        expect(
            reviewOrder(
                rows.filter((r) => r.candidate_correct !== r.baseline_correct),
            ).map((r) => r.i),
        ).toEqual([2, 4, 0]);
        expect(rows.map((r) => r.i)).toEqual([0, 1, 2, 3, 4]);
    });
    const cases = [{ prompt: "Order 702", answer: "ship" }];
    it("requires clean independent cases and only keeps selected fields", () => {
        expect(
            readChecks(
                "input,expected,memo\nOrder 702,ship,skip",
                "a.csv",
                true,
            ),
        ).toEqual(cases);
        expect(
            readChecks(
                "input\tanswer\tgroup id\nOrder 702\tship\t001",
                "a.tsv",
                false,
            ),
        ).toEqual([{ ...cases[0], group: "001" }]);
        expect(() =>
            readChecks("input,answer\nOrder 702,ship", "a.csv", false),
        ).toThrow();
        expect(() =>
            readChecks(
                "input,answer\nOrder 702,ship\nOrder 702,hold",
                "a.csv",
                true,
            ),
        ).toThrow();
        expect(() =>
            readChecks(
                "input,answer\nOrder 702,ship\nOrder 703,",
                "a.csv",
                true,
            ),
        ).toThrow();
        expect(() =>
            readChecks(
                "input,answer\nbuyer@company.invalid,ship",
                "a.csv",
                true,
            ),
        ).toThrow();
        expect(() =>
            readChecks(
                JSON.stringify(
                    Array.from({ length: 65 }, (_, i) => ({
                        input: "Case " + i,
                        answer: "ship",
                    })),
                ),
                "a.json",
                true,
            ),
        ).toThrow();
    });
    it("binds temporary outcomes to the exact inputs and labels", () => {
        const row = {
            input: "Order 702",
            expected: "ship",
            baseline: "hold",
            candidate: "ship",
            baseline_correct: false,
            candidate_correct: true,
        };
        const result = {
            count: 1,
            before: 0,
            after: 1,
            fixed: 1,
            regressed: 0,
            outcomes: [row],
        };
        expect(() => verifyChecks(result, cases)).not.toThrow();
        expect(() => verifyChecks(undefined, cases)).toThrow();
        for (const patch of [
            { count: 0 },
            { regressed: 1 },
            { after: 0 },
            { outcomes: [{ ...row, input: "another" }] },
            { outcomes: [{ ...row, candidate: null }] },
        ]) {
            expect(() =>
                verifyChecks({ ...result, ...patch }, cases),
            ).toThrow();
        }
    });
});

describe("batches of reviewed corrections", () => {
    const prior = [{ prompt: "Case   17", answer: "release", group: "ab" }];
    const more = [{ prompt: "Case 18", answer: "hold", group: "cd" }];
    it("keeps both batches and applies the remaining capacity", () => {
        expect(appendCorrections(prior, more, 2, ["hold", "release"])).toEqual([
            ...prior,
            ...more,
        ]);
        expect(() => appendCorrections(prior, more, 1)).toThrow();
        expect(() =>
            appendCorrections(prior, more, 2, ["release", "pending"]),
        ).toThrow();
        for (const row of [
            { ...more[0], prompt: "case 17" },
            { ...more[0], group: "ab" },
        ]) {
            expect(() => appendCorrections(prior, [row], 3)).toThrow();
        }
        expect(prior).toHaveLength(1);
    });
    it("shows a rising number of false releases even as more decisions are correct overall", () => {
        const outcomes = [
            ["hold", "hold", "release"],
            ["release", "hold", "release"],
            ["release", "hold", "release"],
            ["release", "hold", "hold"],
            ["hold", "hold", "hold"],
        ].map(([expected, baseline, candidate], i) => ({
            input: String(i),
            expected,
            baseline,
            candidate,
            baseline_correct: baseline === expected,
            candidate_correct: candidate === expected,
        }));
        expect(wrongDecisions(outcomes)).toEqual([
            { label: "release", before: 0, after: 1 },
            { label: "hold", before: 3, after: 1 },
        ]);
        expect(outcomes.filter((row) => wrongFor(row, "release"))).toEqual([
            outcomes[0],
        ]);
        expect(outcomes.filter((row) => wrongFor(row, "hold"))).toHaveLength(3);
        expect(wrongDecisions([{ ...outcomes[0], candidate: null }])).toEqual(
            [],
        );
    });
});
