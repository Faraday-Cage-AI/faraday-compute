import { cleanUpload, independent, parseUpload, suggest } from "./upload.ts";
import type { Addition } from "./trial-revision.ts";
import type { TrialCase } from "./cpu-trial.ts";

type Decision = Pick<TrialCase, "baseline_correct" | "candidate_correct">;

// List regressions first, then remaining misses, fixes and stable successes.
// Keep original order within each outcome and leave the comparison intact.
export function reviewOrder<T extends Decision>(rows: T[]) {
    const priority = (r: Decision) =>
        r.candidate_correct
            ? r.baseline_correct
                ? 3
                : 2
            : r.baseline_correct
              ? 0
              : 1;
    return [...rows].sort((a, b) => priority(a) - priority(b));
}

export type Validation = {
    count: number;
    before: number;
    after: number;
    fixed: number;
    regressed: number;
    outcomes: Omit<TrialCase, "new_wording">[];
};

export function readChecks(text: string, file: string, synthetic: boolean) {
    const parsed = parseUpload(text, file);
    if (parsed.inputs.length > 64) throw new Error("Use up to 64 cases.");
    const mapping = suggest(parsed.columns);
    if (
        !mapping.prompt ||
        !mapping.answer ||
        mapping.rejected ||
        (!synthetic && !mapping.group)
    )
        throw new Error(
            synthetic
                ? "Include input and answer columns."
                : "Include input, answer and group ID columns.",
        );
    if (!mapping.group) mapping.group = independent;
    const cleaned = cleanUpload(parsed, mapping, new Set<number>());
    if (
        !cleaned ||
        cleaned.rows.length !== parsed.inputs.length ||
        cleaned.groups !== cleaned.rows.length
    )
        throw new Error(
            "Check for missing fields, repeated cases or groups, and private details. No rows were sent.",
        );
    return cleaned.rows.map(({ prompt, answer, group }) => ({
        prompt,
        answer,
        ...(mapping.group === independent ? {} : { group }),
    }));
}

export function verifyChecks(
    actual: Validation | undefined,
    cases: Addition[],
) {
    if (!actual && !cases.length) return;
    const rows = actual?.outcomes;
    const predictions = (value: unknown, correct: unknown) =>
        typeof correct === "boolean" &&
        (typeof value === "string" || (value === null && !correct));
    if (
        !actual ||
        !cases.length ||
        actual.count !== cases.length ||
        !Array.isArray(rows) ||
        rows.length !== cases.length ||
        rows.some(
            (r, i) =>
                r.input !== cases[i].prompt ||
                r.expected !== cases[i].answer ||
                !predictions(r.baseline, r.baseline_correct) ||
                !predictions(r.candidate, r.candidate_correct),
        ) ||
        actual.before !== rows.filter((r) => r.baseline_correct).length ||
        actual.after !== rows.filter((r) => r.candidate_correct).length ||
        actual.fixed !==
            rows.filter((r) => r.candidate_correct && !r.baseline_correct)
                .length ||
        actual.regressed !==
            rows.filter((r) => r.baseline_correct && !r.candidate_correct)
                .length
    )
        throw new Error("The fresh cases or outcomes changed. Review again.");
}
