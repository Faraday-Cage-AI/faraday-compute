import { caseFold } from "unicode-case-folding";
import {
    caseDigest,
    openCases,
    prepareCases,
    type Example,
    type Receipt,
} from "./local-evaluation.ts";
import type { LabelName } from "./local-lora.ts";

export type TrainingExample = { prompt: string; label: string };
export type Checkpoint = { cases: Example[]; receipt: Receipt; epoch: number };
const normalize = (s: string) => caseFold(s.trim().replace(/\s+/g, " "));

export function readTrainingFile(text: string, name: string, labels: string[]) {
    const parsed = openCases(text, name);
    if (!parsed.prompt || !parsed.answer)
        throw Error("Include prompt and label columns.");
    const result = prepareCases(
        parsed.file,
        parsed.prompt,
        parsed.answer,
        labels,
    );
    if (!result.cases) throw Error(result.warning);
    return result.cases.map(({ prompt, expected }) => ({
        prompt,
        label: expected,
    }));
}
const lines = (text: string) =>
    text
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
export function combine(
    context: string,
    requests: string,
    label: string,
    capacity: number,
    reserved: Example[] = [],
) {
    const parts = lines(context);
    const tasks = lines(requests);
    if (!tasks.length || !label)
        throw Error("Select the correct label and enter a new request.");
    if (Math.max(1, parts.length) * tasks.length > capacity)
        throw Error(
            "Too many combinations. You can add " +
                capacity +
                " more examples.",
        );
    const held = new Set(reserved.map((r) => normalize(r.prompt)));
    if ([...parts, ...tasks].some((p) => held.has(normalize(p))))
        throw Error(
            "This text is in your evaluation. Write an independent example.",
        );
    const rows = (parts.length ? parts : [""]).flatMap((p) =>
        tasks.map((t) => ({ prompt: p ? p + " " + t : t, label })),
    );
    return readTrainingFile(JSON.stringify(rows), "training.json", [label]);
}

export function overlap(rows: TrainingExample[], cases: Example[] = []) {
    const reserved = new Set(cases.map((x) => normalize(x.prompt)));
    const seen = new Set<string>();
    for (const [i, row] of rows.entries()) {
        const input = normalize(row.prompt);
        if (reserved.has(input))
            return (
                "Example " +
                (i + 1) +
                " is in your evaluation. Write an independent example."
            );
        if (seen.has(input))
            return "Example " + (i + 1) + " repeats a training input.";
        seen.add(input);
    }
    return "";
}

export function focusLabel({ cases, receipt }: Checkpoint) {
    const counts = new Map<string, number>();
    cases.forEach(({ expected }, i) => {
        if (receipt.predictions[i].tuned.label !== expected)
            counts.set(expected, (counts.get(expected) ?? 0) + 1);
    });
    return [...counts].sort((a, b) => b[1] - a[1])[0];
}

export async function trainingDigest(
    examples: TrainingExample[],
    names?: LabelName[] | null,
) {
    const labels = new Map(names?.map(({ label, name }) => [label, name]));
    return caseDigest(
        examples.map(({ prompt, label }) => ({
            prompt,
            expected: labels.get(label) ?? label,
        })),
    );
}
