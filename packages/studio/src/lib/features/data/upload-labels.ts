import {
    cleanUpload,
    editableCell,
    independent,
    privateHeader,
    reservedInput,
    promptWithContext,
    suggest,
    type ParsedUpload,
} from "./upload.ts";
import { isTextCell } from "./upload-json.ts";
import { contextLookup, type ContextLookup } from "./record-context.ts";

export type LabelRow = {
    prompt: string;
    // Only an explicit "Each question is independent" selection uses null.
    group: string | null;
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

export function requestField(column: string) {
    return (
        !privateHeader(column) &&
        !reservedInput(column) &&
        !/^(?:reply|answer|response|candidate)[ _.-]?[ab]$/i.test(column)
    );
}

// Resolve only the fields the reviewer picked. Use the original row for
// type checks, case ID matching and errors even when other cells are skipped.
export function mapRequests(
    source: ParsedUpload,
    prompt: string,
    group: string,
    context = "",
): Labels | null {
    const fields = [prompt, ...(context ? [context] : [])];
    if (
        fields.some((f) => !source.columns.includes(f) || !requestField(f)) ||
        new Set([...fields, group]).size !== fields.length + 1 ||
        (group !== independent &&
            (!source.columns.includes(group) ||
                group.trim().toLowerCase() === "context" ||
                (!requestField(group) && !suggest([group]).group)))
    )
        return null;
    const invalid = /^(?:null|n\/a|undefined|nan)$/i;
    const rows: LabelRow[] = [],
        omitted: number[] = [];
    const enriched: LabelRow[] = [];
    let blocked: number | undefined;
    for (const record of source.inputs) {
        const request = editableCell(record, prompt),
            id = group === independent ? null : editableCell(record, group);
        if (
            !request ||
            !isTextCell(record.data, prompt) ||
            request.length > 4000 ||
            invalid.test(request) ||
            (id !== null &&
                (!id ||
                    id.length > 1000 ||
                    invalid.test(id) ||
                    typeof record.data?.[group] === "boolean"))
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
    return {
        paired: false,
        rows,
        omitted,
        lookup:
            group === independent
                ? undefined
                : contextLookup(source, rows, group),
    };
}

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
    if (!other.length || context)
        return mapRequests(source, prompt, group, context);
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
    const plain = mapRequests(
        {
            columns: source.columns,
            inputs: source.inputs.filter(
                ({ data }) =>
                    data && other.every((c) => !Object.hasOwn(data, c)),
            ),
        },
        prompt,
        group,
    );
    if (!plain) return null;
    const { rows, omitted } = plain;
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
    const input = group === null ? { prompt } : { prompt, group };
    if (typeof decision === "object") {
        if (pairs) return null;
        return { ...input, answer: decision.written.trim() };
    }
    if (!replies || (decision !== "a" && decision !== "b")) return null;
    const [answer, rejected] =
        decision === "a" ? replies : [replies[1], replies[0]];
    return { ...input, answer, ...(pairs ? { rejected } : {}) };
}

// Only project explicit selections. A tie never chooses an arbitrary winner
// and a written answer never invents a rejected alternative.
export function projectLabels(
    rows: LabelRow[],
    decisions: Decision[],
    pairs: boolean,
) {
    const byPrompt = rows.length > 0 && rows.every((r) => r.group === null);
    const columns = [
        ...(byPrompt ? [] : ["group"]),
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
    const mapping = suggest(columns);
    if (byPrompt) mapping.group = independent;
    const review = cleanUpload(parsed, mapping, new Set())!;
    return { parsed, review };
}
