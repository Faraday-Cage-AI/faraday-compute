import {
    cleanUpload,
    editableCell,
    suggest,
    type ParsedUpload,
} from "./upload.ts";

export type LabelRow = {
    prompt: string;
    group: string;
    row: number;
    replies?: [string, string];
};
export type Labels = {
    paired: boolean;
    rows: LabelRow[];
    omitted: number[];
};

export type Decision = "a" | "b" | "tie" | "skip" | { written: string };

// Only take over unambiguous exports. Unknown columns and already ranked
// answers stay in the existing mapping flow.
export function startLabels(source: ParsedUpload): Labels | null {
    const { prompt, group, answer, rejected } = suggest(source.columns);
    if (!prompt || !group || answer || rejected) return null;
    const other = source.columns.filter((c) => c !== prompt && c !== group);
    if (other.length) {
        const names = other.map((c) => c.toLowerCase().replace(/[ _.-]/g, ""));
        const prefix = ["reply", "response", "answer", "candidate"].find(
            (p) => names.includes(p + "a") && names.includes(p + "b"),
        );
        if (!prefix || other.length !== 2) return null;
        const pairs = cleanUpload(
            source,
            { prompt, group, answer: other[0], rejected: other[1] },
            new Set(),
        );
        if (!pairs) return null;
        const flips = crypto.getRandomValues(new Uint8Array(pairs.rows.length));
        return {
            paired: true,
            omitted: pairs.skipped.map((r) => r.row),
            rows: pairs.rows.map(
                ({ row, group, prompt, answer, rejected }, i) => ({
                    row,
                    group,
                    prompt,
                    replies:
                        flips[i] % 2
                            ? [answer, rejected!]
                            : [rejected!, answer],
                }),
            ),
        };
    }
    const rows: LabelRow[] = [],
        omitted: number[] = [];
    for (const record of source.inputs) {
        const request = editableCell(record, prompt),
            id = editableCell(record, group);
        if (
            !request ||
            !id ||
            request.length > 4000 ||
            id.length > 1000 ||
            [request, id].some((v) => /^(?:null|n\/a|undefined|nan)$/i.test(v))
        ) {
            omitted.push(record.row);
            continue;
        }
        rows.push({ row: record.row, group: id, prompt: request });
    }
    return { paired: false, rows, omitted };
}

function selected(row: LabelRow, decision: Decision, pairs: boolean) {
    const { group, prompt, replies } = row;
    if (typeof decision === "object") {
        if (pairs) return null;
        return { prompt, group, answer: decision.written.trim() };
    }
    if (!replies || (decision !== "a" && decision !== "b")) return null;
    const [answer, rejected] =
        decision === "a" ? replies : [replies[1], replies[0]];
    return { prompt, group, answer, ...(pairs ? { rejected } : {}) };
}

// Only project explicit selections. A tie never chooses an arbitrary winner
// and a written answer never invents a rejected alternative.
export function projectLabels(
    rows: LabelRow[],
    decisions: Decision[],
    pairs: boolean,
) {
    const columns = [
        "group",
        "prompt",
        "answer",
        ...(pairs ? ["rejected"] : []),
    ];
    const inputs = rows.flatMap((row, i) => {
        const decision = decisions[i];
        const data = decision && selected(row, decision, pairs);
        return data ? [{ row: row.row, data }] : [];
    });
    const parsed = { columns, inputs };
    const review = cleanUpload(parsed, suggest(columns), new Set())!;
    return { parsed, review };
}
