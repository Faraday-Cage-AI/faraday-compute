import {
    cleanUpload,
    editableCell,
    independent,
    privateHeader,
    reservedInput,
    promptWithContext,
    suggest,
    type ParsedUpload,
    type Example,
    normalizedValue,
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
    if (other.length !== 2 || !replyColumns(other).first) return null;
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
    omitted.push(...pairs.skipped.map((r) => r.row));
    rows.push(...blindPairs(pairs.rows));
    return {
        paired: true,
        rows: rows.sort((a, b) => a.row - b.row),
        omitted: omitted.sort((a, b) => a - b),
    };
}

// Only suggest a single, explicitly named pair. Neither side is a winner.
export function replyColumns(columns: string[]) {
    const key = (c: string) =>
        c
            .trim()
            .toLowerCase()
            .replace(/[ _.-]/g, "");
    const pick = (name: string) => {
        const matches = columns.filter((c) => key(c) === name);
        return matches.length === 1 ? matches[0] : "";
    };
    const pairs = ["reply", "response", "answer", "candidate"]
        .map((root) => ({ first: pick(root + "a"), second: pick(root + "b") }))
        .filter(({ first, second }) => first && second);
    return pairs.length === 1 ? pairs[0] : { first: "", second: "" };
}

export type PairFields = {
    prompt: string;
    group: string;
    first: string;
    second: string;
    context: string;
};

export function replyField(column: string) {
    return (
        !privateHeader(column) &&
        !suggest([column]).group &&
        column.trim().toLowerCase() !== "context"
    );
}

// Keep the original row numbers, and project only selected text. The two
// candidates are unordered even when duplicate exports swap their columns.
export function mapReplyPairs(
    source: ParsedUpload,
    fields: PairFields,
): Labels | string {
    const { prompt, group, first, second, context } = fields;
    if (!prompt || !group || !first || !second)
        return "Choose a request, a group and two reply columns.";
    const used = [prompt, group, first, second, ...(context ? [context] : [])];
    if (
        new Set(used).size !== used.length ||
        ![first, second].every(
            (c) => source.columns.includes(c) && replyField(c),
        )
    )
        return "Use separate columns for the request, group, replies and facts.";
    const mapped = mapRequests(source, prompt, group, context);
    if (!mapped) return "Check the request and group columns.";
    if (mapped.context && "blocked" in mapped.context)
        return (
            "Check the facts on row " +
            mapped.context.blocked +
            ". Correct the file or leave out the facts."
        );
    const messages = mapped.context?.rows ?? mapped.rows;
    const records = new Map(source.inputs.map((r) => [r.row, r]));
    const omitted = [...mapped.omitted];
    const inputs: ParsedUpload["inputs"] = [];
    for (const message of messages) {
        const record = records.get(message.row)!;
        const text = (key: string) =>
            isTextCell(record.data, key) ? editableCell(record, key) : "";
        const a = text(first),
            b = text(second);
        if (!a || !b) {
            omitted.push(message.row);
            continue;
        }
        if (
            context &&
            [a, b].some(
                (v) => normalizedValue(v) === normalizedValue(text(context)),
            )
        )
            return (
                "The facts on row " +
                message.row +
                " repeat a reply. Check the column before continuing."
            );
        const [answer, rejected] = [a, b].sort();
        inputs.push({
            row: message.row,
            data: {
                prompt: message.prompt,
                group: message.group,
                answer,
                rejected,
            },
        });
    }
    const pairs = cleanUpload(
        { columns: ["prompt", "group", "answer", "rejected"], inputs },
        {
            prompt: "prompt",
            group: group === independent ? independent : "group",
            answer: "answer",
            rejected: "rejected",
        },
        new Set(),
    )!;
    omitted.push(...pairs.skipped.map((r) => r.row));
    return {
        paired: true,
        rows: blindPairs(pairs.rows, group === independent),
        omitted: omitted.sort((a, b) => a - b),
    };
}

function blindPairs(pairs: Example[], byPrompt = false): LabelRow[] {
    const flips = crypto.getRandomValues(new Uint8Array(pairs.length));
    return pairs.map(({ row, prompt, group, answer, rejected }, i) => ({
        row,
        prompt,
        group: byPrompt ? null : group,
        replies: flips[i] % 2 ? [answer, rejected!] : [rejected!, answer],
    }));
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
