import {
    editableCell,
    parseUpload,
    promptWithContext,
    suggest,
    type InputRow,
    type ParsedUpload,
} from "./upload.ts";

type Request = { row: number; prompt: string };
export type Matches = {
    rows: (Request & { matchedRow: number })[];
    unused: number;
};
export type ContextLookup = {
    column: string;
    match: (text: string, name: string) => Matches;
};

// Compare the original ID spelling. Never merge different accounts by
// case-folding, converting to numbers or using a row's position as its ID.
function identifier(record: InputRow, column: string) {
    const id = editableCell(record, column);
    return id &&
        id === record.data?.[column] &&
        id.length <= 1000 &&
        !/[\r\n\t]/.test(id) &&
        !/^(?:null|n\/a|undefined|nan)$/i.test(id)
        ? id
        : undefined;
}

// Keep identifiers in a local lookup. Neither preview nor resulting messages
// include a copy of the ID column or any other fields from the second file.
export function contextLookup(
    source: ParsedUpload,
    requests: Request[],
    selectedKey?: string,
): ContextLookup | undefined {
    const keys = source.columns.filter((name) =>
        selectedKey ? name === selectedKey : suggest([name]).group,
    );
    if (keys.length !== 1 || !requests.length) return;
    const column = keys[0];
    const byRow = new Map(source.inputs.map((record) => [record.row, record]));
    const keyed: (Request & { id: string })[] = [];
    for (const { row, prompt } of requests) {
        const record = byRow.get(row);
        const id = record && identifier(record, column);
        if (!id) return;
        keyed.push({ row, prompt, id });
    }
    return {
        column,
        match: (text, name) => matchRecords(column, keyed, text, name),
    };
}

function matchRecords(
    column: string,
    requests: (Request & { id: string })[],
    text: string,
    name: string,
): Matches {
    const { columns, inputs } = parseUpload(text, name, "prompts");
    const named = (key: string) =>
        columns.find(
            (c) => c.trim().toLowerCase() === key.trim().toLowerCase(),
        );
    const key = named(column);
    const context = named("context");
    if (!key || !context)
        throw new Error("Include columns named " + column + " and context.");

    const index = new Map<string, InputRow>();
    for (const record of inputs) {
        const id = identifier(record, key);
        if (!id)
            throw new Error(
                "Check the ID and columns on context row " +
                    record.row +
                    ". Use a complete ID without surrounding spaces or private details.",
            );
        const previous = index.get(id);
        if (previous)
            throw new Error(
                "Context rows " +
                    previous.row +
                    " and " +
                    record.row +
                    " share an ID. Keep one record per ID.",
            );
        index.set(id, record);
    }

    const missing = requests.filter(({ id }) => !index.has(id));
    if (missing.length)
        throw new Error(
            "No match for request " +
                (missing.length === 1 ? "row " : "rows ") +
                missing
                    .slice(0, 8)
                    .map((r) => r.row)
                    .join(", ") +
                (missing.length > 8
                    ? " and " + (missing.length - 8) + " more"
                    : "") +
                ". Check capitalization and leading zeros.",
        );

    const used = new Set<string>();
    const rows = requests.map(({ row, id, prompt }) => {
        const record = index.get(id)!;
        const combined = promptWithContext(record, prompt, context);
        if (!combined)
            throw new Error(
                "Check context row " +
                    record.row +
                    " for request row " +
                    row +
                    ". Use one line of text without private details. Keep the combined prompt within 4,000 characters.",
            );
        used.add(id);
        return { row, matchedRow: record.row, prompt: combined };
    });
    return { rows, unused: inputs.length - used.size };
}
