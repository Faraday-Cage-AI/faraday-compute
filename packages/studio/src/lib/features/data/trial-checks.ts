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

// Stage a whole file or none of it. A malformed row must never disappear
// silently between selecting a file and approving the next training version.
export function appendCorrections(
    existing: Addition[],
    incoming: Addition[],
    capacity: number,
    labels?: string[],
) {
    if (!incoming.length || existing.length + incoming.length > capacity)
        throw new Error(
            "This version has room for " +
                (capacity - existing.length) +
                " more examples.",
        );
    const rows = [...existing, ...incoming];
    const inputs = rows.map((r) =>
        r.prompt.trim().replace(/\s+/g, " ").toLowerCase(),
    );
    const groups = rows.flatMap((r) => (r.group ? [r.group] : []));
    if (
        new Set(inputs).size !== inputs.length ||
        new Set(groups).size !== groups.length
    )
        throw new Error(
            "An input or group is already in review. Remove duplicates and try again.",
        );
    if (labels && incoming.some((r) => !labels.includes(r.answer)))
        throw new Error(
            "A correction uses an unknown label. Match the labels in your training data.",
        );
    return rows;
}

type Outcome = Validation["outcomes"][number];

export function wrongDecisions(rows: Outcome[]) {
    const totals = new Map<
        string,
        { label: string; before: number; after: number }
    >();
    function count(label: string | null, field: "before" | "after") {
        if (label === null) return;
        const item = totals.get(label) ?? { label, before: 0, after: 0 };
        item[field]++;
        totals.set(label, item);
    }
    for (const row of rows) {
        if (!row.baseline_correct) count(row.baseline, "before");
        if (!row.candidate_correct) count(row.candidate, "after");
    }
    return [...totals.values()].sort(
        (a, b) =>
            b.after - b.before - (a.after - a.before) ||
            b.after - a.after ||
            a.label.localeCompare(b.label),
    );
}

export function wrongFor(row: Outcome, label: string) {
    return (
        (!row.baseline_correct && row.baseline === label) ||
        (!row.candidate_correct && row.candidate === label)
    );
}
