import {
    cleanUpload,
    editableCell,
    promptWithContext,
    suggest,
    type ParsedUpload,
} from "./upload.ts";
import { contextLookup, type ContextLookup } from "./record-context.ts";

export type LabelRow = {
    prompt: string;
    group: string;
    row: number;
    replies?: [string, string];
};
export type Labels = {
    paired: boolean;
    lookup?: ContextLookup;
    rows: LabelRow[];
    omitted: number[];
    context?: { rows: LabelRow[] } | { blocked: number };
};

export type Decision = "a" | "b" | "tie" | "skip" | { written: string };

// Only take over unambiguous exports. Unknown columns and already ranked
// answers stay in the existing mapping flow.
export function startLabels(source: ParsedUpload): Labels | null {
    const { prompt, group, answer, rejected } = suggest(source.columns);
    if (!prompt || !group || answer || rejected) return null;
    const other = source.columns.filter((c) => c !== prompt && c !== group);
    // A single, explicit context column can accompany unanswered requests.
    // Do not guess which facts a supplied pair of replies was based on.
    const context =
        other.length === 1 && other[0].trim().toLowerCase() === "context"
            ? other[0]
            : undefined;
    const original =
        other.length && !context
            ? source.inputs.filter(
                  ({ data }) =>
                      data &&
                      other.every((column) => !Object.hasOwn(data, column)),
              )
            : source.inputs;
    const rows: LabelRow[] = [],
        omitted: number[] = [];
    const enriched: LabelRow[] = [];
    let blocked: number | undefined;
    for (const record of original) {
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
        if (context && blocked === undefined) {
            const combined = promptWithContext(record, request, context);
            if (combined)
                enriched.push({ row: record.row, group: id, prompt: combined });
            else blocked = record.row;
        }
    }
    if (context)
        return {
            rows,
            omitted,
            paired: false,
            context: blocked === undefined ? { rows: enriched } : { blocked },
        };
    if (!other.length)
        return {
            paired: false,
            rows,
            omitted,
            lookup: contextLookup(source, rows),
        };
    const names = other.map((c) => c.toLowerCase().replace(/[ _.-]/g, ""));
    if (
        other.length !== 2 ||
        !["reply", "response", "answer", "candidate"].some(
            (p) => names.includes(p + "a") && names.includes(p + "b"),
        )
    )
        return null;
    // A JSON export can include requests with no answers alongside complete
    // pairs. A partial schema is ambiguous. Keep it in the column mapper.
    const pairedRows = source.inputs.filter(
        ({ data }) =>
            !data || other.some((column) => Object.hasOwn(data, column)),
    );
    if (
        pairedRows.some(
            ({ data }) =>
                data && other.some((column) => !Object.hasOwn(data, column)),
        )
    )
        return null;
    const pairs = cleanUpload(
        { columns: source.columns, inputs: pairedRows },
        { prompt, group, answer: other[0], rejected: other[1] },
        new Set(),
    );
    if (!pairs) return null;
    const flips = crypto.getRandomValues(new Uint8Array(pairs.rows.length));
    omitted.push(...pairs.skipped.map((r) => r.row));
    for (const [i, pair] of pairs.rows.entries()) {
        const { row, group, prompt, answer, rejected } = pair;
        if (!rejected) return null;
        rows.push({
            row,
            group,
            prompt,
            replies: flips[i] % 2 ? [answer, rejected] : [rejected, answer],
        });
    }
    return {
        paired: true,
        rows: rows.sort((a, b) => a.row - b.row),
        omitted: omitted.sort((a, b) => a - b),
    };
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
