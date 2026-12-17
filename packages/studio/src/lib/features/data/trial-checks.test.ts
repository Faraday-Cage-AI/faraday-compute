import { describe, expect, it } from "vitest";
import { readChecks, verifyChecks } from "./trial-checks.ts";

describe("fresh prediction checks", () => {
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
