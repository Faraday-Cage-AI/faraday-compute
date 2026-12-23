import {
    editableCell,
    field,
    missing,
    normalizedValue,
    suggest,
    type Example,
    type Mapping,
    type ParsedUpload,
} from "./upload.ts";
import { contextLookup, type Matches } from "./record-context.ts";

// Mirror the restricted local MCP projection. Do not pull in free text, names,
// outcomes or arbitrary columns just because they discriminate between cases.
const quantities = new Set(
    "stock onhand stockonhand available availableqty availablequantity reserved reservedqty reservedquantity demand requested requestedqty requestedquantity orderqty orderquantity itemqty quantity qty minimumstock reorderpoint capacity leadtime leadtimedays budget amount expense limit unitprice price threshold".split(
        " ",
    ),
);
const primary =
    "requested requestedqty requestedquantity orderqty orderquantity itemqty quantity qty demand amount expense stock available".split(
        " ",
    );
const grades = new Set(["qa", "qagrade", "qualitygrade"]);
const key = (name: string) => name.toLowerCase().replace(/[\s._#-]/g, "");

export function prepareFields(source: ParsedUpload) {
    const mapping = suggest(source.columns);
    const candidates = source.columns.filter(
        (column) =>
            /^[A-Za-z][A-Za-z0-9 ._-]{0,79}$/.test(column) &&
            (quantities.has(key(column)) || grades.has(key(column))),
    );
    const typed = candidates.filter((column) => {
        const name = key(column);
        const pattern = grades.has(name)
            ? /^[A-Za-z]$/
            : /^-?(0|[1-9][0-9]{0,8})(\.[0-9]{1,6})?$/;
        return source.inputs.every((r) =>
            pattern.test(field(r.data?.[column])),
        );
    });
    const withheld: string[] = [];
    const usable = typed.filter((column) => {
        if (Object.values(mapping).includes(column)) return false;
        for (const label of [mapping.answer, mapping.rejected]) {
            if (!label) continue;
            const labeled = source.inputs.filter(
                ({ data }) => !missing(field(data?.[label])),
            );
            if (
                labeled.length &&
                labeled.every(
                    ({ data }) =>
                        normalizedValue(field(data?.[column])) ===
                        normalizedValue(field(data?.[label])),
                )
            ) {
                withheld.push(column);
                return false;
            }
        }
        return true;
    });
    if (
        !mapping.prompt &&
        usable.length >= 2 &&
        mapping.answer &&
        mapping.group &&
        !source.columns.some((k) => suggest([k]).prompt)
    ) {
        for (const name of primary) {
            const matches = usable.filter((k) => key(k) === name);
            if (matches.length) {
                if (matches.length === 1) mapping.prompt = matches[0];
                break;
            }
        }
    }
    const incomplete = candidates.filter(
        (k) => !typed.includes(k) && !Object.values(mapping).includes(k),
    );
    if (!mapping.answer || !mapping.group || !mapping.prompt)
        return { mapping, extras: [], withheld, incomplete };
    const extras = usable.filter((column) => column !== mapping.prompt);
    if (extras.length > 16) incomplete.push(...extras);
    return {
        mapping,
        extras: extras.length <= 16 ? extras : [],
        withheld,
        incomplete,
    };
}

export function profileRows(rows: Example[], total: number) {
    const counts = new Map<string, number>();
    let copied = 0;
    for (const row of rows) {
        const answer = normalizedValue(row.answer);
        counts.set(answer, (counts.get(answer) ?? 0) + 1);
        if (normalizedValue(row.prompt) === answer) copied++;
    }
    const largest = Math.max(0, ...counts.values());
    return {
        percent: total ? Math.floor((100 * rows.length) / total) : 0,
        answers: counts.size,
        largest,
        copied,
        imbalanced:
            counts.size >= 2 &&
            counts.size <= 12 &&
            largest >= 4 * Math.min(...counts.values()),
    };
}

// The original source stays separate so changing the mapping cannot reuse a stale join.
export function supportingFacts(source: ParsedUpload, mapping: Mapping) {
    if (
        !mapping.answer ||
        !mapping.prompt ||
        !mapping.group ||
        source.columns.some((c) => c.toLowerCase() === "context")
    )
        return;
    const requests = source.inputs.map((r) => ({
        row: r.row,
        prompt: editableCell(r, mapping.prompt),
    }));
    if (requests.some((r) => !r.prompt)) return;
    return contextLookup(source, requests, mapping.group);
}

export function includeFacts(
    source: ParsedUpload,
    mapping: Mapping,
    result: Matches,
): ParsedUpload {
    if (result.rows.length !== source.inputs.length)
        throw new Error("Match the current file again.");
    const inputs = source.inputs.map((record, i) => {
        const match = result.rows[i];
        const prefix = editableCell(record, mapping.prompt) + " ";
        if (match.row !== record.row || !match.prompt.startsWith(prefix))
            throw new Error("Match the current file again.");
        return {
            row: record.row,
            data: {
                ...record.data,
                context: match.prompt.slice(prefix.length),
            },
        };
    });
    return { columns: [...source.columns, "context"], inputs };
}
