import Papa from "papaparse";
import { caseFold } from "unicode-case-folding";
import {
    isTextCell,
    parseRecord,
    sameJsonAnswer,
    trainingRecord,
} from "./upload-json.ts";

export const independent = "__faraday_independent_questions__";
export const roles = ["prompt", "answer", "group"] as const;
export type Mapping = Record<(typeof roles)[number], string> & {
    rejected?: string;
};
export type Example = {
    row: number;
    prompt: string;
    answer: string;
    rejected?: string;
    group: string;
};
export type InputRow = { row: number; data: Record<string, unknown> | null };
export interface ParsedUpload {
    columns: string[];
    inputs: InputRow[];
}

const aliases = {
    prompt: [
        "question",
        "prompt",
        "input",
        "request",
        "instruction",
        "user message",
        "ticket",
        "description",
        "query",
        "subject",
        "transcript",
        "ocr text",
        "caption",
        "document text",
    ],
    answer: [
        "chosen",
        "preferred answer",
        "approved answer",
        "reviewed answer",
        "correct answer",
        "corrected answer",
        "expected",
        "answer",
        "resolution",
        "completion",
        "target",
        "label",
        "response",
        "output",
        "decision",
        "status",
    ],
    rejected: [
        "rejected",
        "rejected answer",
        "rejected response",
        "incorrect answer",
    ],
    group: [
        "group",
        "group id",
        "conversation id",
        "thread id",
        "order id",
        "order number",
        "ticket id",
        "entity id",
        "account id",
        "customer id",
        "case id",
        "document id",
        "recording id",
        "image id",
        "video id",
        "reference",
        "id",
    ],
};
const normalized = (s: string) => s.toLowerCase().replace(/[\s._#-]/g, "");
const reserved = new Set(
    [...aliases.group, ...aliases.answer, ...aliases.rejected].map(normalized),
);
// An automatic proposal cannot use a known identifier or target as a feature.
export const reservedInput = (name: string) => reserved.has(normalized(name));

const trainingFields = new Set(
    [...aliases.prompt, ...aliases.answer, ...aliases.rejected].map(normalized),
);
const trainingField = (column: string) =>
    trainingFields.has(normalized(column));

export function suggest(columns: string[]): Mapping {
    function pick(role: keyof Mapping) {
        for (const alias of aliases[role]) {
            const matches = columns.filter(
                (c) => normalized(c) === normalized(alias),
            );
            if (matches.length) return matches.length === 1 ? matches[0] : "";
        }
        return "";
    }
    return {
        prompt: pick("prompt"),
        answer: pick("answer"),
        group: pick("group"),
        ...(pick("rejected") ? { rejected: pick("rejected") } : {}),
    };
}

export function parseUpload(
    raw: string,
    name: string,
    purpose: "training" | "prompts" | "guided" = "training",
): ParsedUpload {
    const promptsOnly = purpose === "prompts";
    const allowSingle = purpose !== "training";
    if (new TextEncoder().encode(raw).length > 1048576)
        throw new Error("Use a file up to 1 MiB.");
    const text = raw.replace(/^\uFEFF/, "").replace(/[\r\n]+$/, "");
    if (!text || text.includes("\uFFFD"))
        throw new Error("Choose a nonempty UTF-8 export.");
    let columns: string[] = [];
    let inputs: InputRow[] = [];
    const file = name.toLowerCase();
    if (/\.(?:json|jsonl|ndjson)$/.test(file)) {
        if (file.endsWith(".json") || text.trimStart().startsWith("[")) {
            let parsed: unknown;
            try {
                parsed = parseRecord(text);
            } catch (error) {
                if (!(error instanceof SyntaxError)) throw error;
                // Syntax errors can carry raw data, so only surface a fixed message.
            }
            if (!Array.isArray(parsed))
                throw new Error(
                    "Use a JSON array of records or one record per line in a JSONL file.",
                );
            inputs = parsed.map((v: unknown, i: number) => ({
                row: i + 1,
                data: trainingRecord(v, i + 1, trainingField),
            }));
        } else {
            text.split(/\r?\n/).forEach((line, i) => {
                if (!line.trim()) return;
                let data: InputRow["data"] = null;
                try {
                    data = trainingRecord(
                        parseRecord(line),
                        i + 1,
                        trainingField,
                    );
                } catch (error) {
                    if (!(error instanceof SyntaxError)) throw error;
                    /* Count the line as malformed. */
                }
                inputs.push({ row: i + 1, data });
            });
        }
        columns = [
            ...new Set(inputs.flatMap(({ data }) => Object.keys(data ?? {}))),
        ];
    } else if (/\.(?:csv|tsv)$/.test(file)) {
        // Prompt-only sheets can have one column or omit the final blank
        // context cell. Use their header to detect the separator, then parse
        // the entire file with strict quote and row-width checks.
        const delimitersToGuess = [",", "\t", ";", "|"];
        let delimiter = file.endsWith(".tsv") ? "\t" : "";
        if (promptsOnly && !delimiter) {
            const header = text.trimStart().split(/[\r\n]/, 1)[0];
            delimiter = Papa.parse<string[]>(header, { delimitersToGuess }).meta
                .delimiter;
        }
        // Keep blank rows out of separator detection without removing their
        // positions in the spreadsheet. A quoted line break is part of one row.
        if (!delimiter) {
            const sample = Papa.parse<string[]>(text, {
                delimitersToGuess,
                skipEmptyLines: "greedy",
                preview: 10,
            });
            if (!sample.errors.length) delimiter = sample.meta.delimiter;
            else if (
                allowSingle &&
                sample.errors.every(
                    (err) => err.code === "UndetectableDelimiter",
                )
            ) {
                // Parse the header alone so quoted commas and pipes stay
                // inside the field. Reject a real separator with missing cells.
                const first = text.split(/[\r\n]/).find((line) => line.trim());
                if (
                    first &&
                    Papa.parse<string[]>(first, { delimitersToGuess }).data[0]
                        ?.length === 1
                )
                    delimiter = ",";
            }
        }
        const rows = Papa.parse<string[]>(text, {
            delimiter,
            delimitersToGuess,
        });
        if (rows.errors.length)
            throw new Error(
                "Check the delimiter and quotes in the file. Use comma, tab, semicolon or pipe separators.",
            );
        const populated = (cells: string[]) => cells.some((s) => s.trim());
        const headerRow = rows.data.findIndex(populated);
        columns = (rows.data[headerRow] ?? []).map((s) => s.trim());
        // Only an unanswered request with an explicit group can omit
        // trailing context during training import. Never pad labeled data.
        const { prompt, group } = suggest(columns);
        const optionalLast =
            columns.at(-1)?.toLowerCase() === "context" &&
            (promptsOnly || (columns.length === 3 && prompt && group));
        rows.data.forEach((values, i) => {
            if (i <= headerRow || !populated(values)) return;
            if (optionalLast && values.length === columns.length - 1)
                values.push("");
            inputs.push({
                row: i + 1,
                data:
                    values.length === columns.length
                        ? Object.fromEntries(
                              columns.map((k, j) => [k, values[j]]),
                          )
                        : null,
            });
        });
    } else throw new Error("Choose CSV, TSV, JSON or JSONL.");
    if (
        !inputs.length ||
        inputs.length > 1000 ||
        inputs.some((r) => r.row > 10000)
    )
        throw new Error(
            "Use 1 to 1,000 records, with a header for CSV or TSV.",
        );
    if (
        columns.length < (allowSingle ? 1 : 2) ||
        columns.length > 100 ||
        columns.some(
            (c) =>
                !c.trim() ||
                c === independent ||
                c.length > 120 ||
                contact.test(c) ||
                sensitive.test(c) ||
                control.test(c),
        ) ||
        new Set(columns.map((c) => c.trim().toLowerCase())).size !==
            columns.length
    )
        throw new Error(
            allowSingle
                ? "Use 1 to 100 distinct column names, including a prompt, question or input column."
                : "Use 2 to 100 distinct column names, including a question and an approved answer.",
        );
    if (promptsOnly) return { columns, inputs };
    const target = suggest(columns).answer;
    if (target) {
        const other = columns.filter(
            (c) =>
                c !== target &&
                aliases.answer.some((a) => normalized(a) === normalized(c)),
        );
        if (
            other.length &&
            inputs.some(
                ({ data }) =>
                    data &&
                    missing(field(data[target])) &&
                    other.some((c) => !missing(field(data[c]))),
            )
        )
            throw new Error(
                "Mixed answer columns. Put all approved answers in one column before importing.",
            );
    }
    return { columns, inputs };
}

const contact = /@[^\s@]{1,128}\.[a-z]{2,}|\+\d[\d ().-]{8,}\d/i;
const control =
    // eslint-disable-next-line no-control-regex -- refuse embedded control characters before upload
    /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\u0085\u2028\u2029\ud800-\udfff]/u;
const sensitive =
    /(?:\[REDACTED\]|-----BEGIN [A-Z ]*PRIVATE KEY-----|Bearer\s+\S+|(?:password|passwd|api[_ -]?key|secret|(?:access|refresh|auth)[_ -]?token|authorization|cookie|credential)["']?\s*[=:]\s*\S+|\b(?:sk-|gh[pousr]_|AKIA|fc[ti]_|eyJ)[\w.-]{10,})/i;
export const field = (v: unknown) =>
    typeof v === "string"
        ? v.replace(/\r\n?/g, "\n").trim()
        : typeof v === "boolean" ||
            (typeof v === "number" && Number.isFinite(v))
          ? String(v)
          : "";
export const missing = (s: string) => /^(?:null|n\/a|undefined|nan)?$/i.test(s);
export const normalizedValue = (s: string) =>
    caseFold(s.trim().replace(/\s+/g, " "));

// Bound the local part so a long damaged field can't trigger quadratic scanning.
// Fail closed if an address isn't one we can fully replace.
const email =
    /(?<![^\s<>()[\],;"@:=])[^\s<>()[\],;"@:=]{1,128}@[^\s<>()[\],;"@]{1,128}\.[a-z]{2,}\b/gi;
// Only replace complete numbers with a known end. A free-form sequence of
// spaces and digits can swallow the next quantity or the start of a date.
const phone =
    /\+(?:1[ .-]?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}|[1-9]\d{9,14})\b(?![.-]\d)/g;

export function maskContact(text: string) {
    // Never turn a detected credential into a value that can pass the check.
    if (
        text.length > 4000 ||
        (!text.includes("@") && !text.includes("+")) ||
        sensitive.test(text)
    )
        return text;
    return text.replace(email, "[email]").replace(phone, "[phone]");
}

export function editableCell(row: InputRow, column: string) {
    const value =
        row.data && Object.hasOwn(row.data, column)
            ? field(row.data[column])
            : "";
    return sensitive.test(value) || contact.test(value) || control.test(value)
        ? ""
        : value;
}

// Build the same single user message for drafting and blind comparisons.
// Recheck the join in case the two individually safe cells form a secret.
export function promptWithContext(
    row: InputRow,
    prompt: string,
    column: string,
) {
    const facts = editableCell(row, column);
    if (!isTextCell(row.data, column) || missing(facts) || /[\r\n]/.test(facts))
        return "";
    const combined = prompt + " " + facts;
    if (combined.length > 4000) return "";
    return editableCell({ row: row.row, data: { combined } }, "combined");
}

export const privateHeader = (name: string) =>
    /(?:password|passwd|secret|token|authorization|cookie|credential|api.?key)/i.test(
        name,
    );

export function extraColumns(parsed: ParsedUpload, mapping: Mapping) {
    const occupied = new Set(Object.values(mapping));
    return parsed.columns.filter((c) => !occupied.has(c) && !privateHeader(c));
}

export function cleanUpload(
    parsed: ParsedUpload,
    mapping: Mapping,
    excluded: ReadonlySet<number>,
    { extras = [], mask = false }: { extras?: string[]; mask?: boolean } = {},
) {
    const allowed = new Set(extraColumns(parsed, mapping));
    if (
        Object.values(mapping).some((c) => c && privateHeader(c)) ||
        extras.some((c) => !allowed.has(c)) ||
        extras.length !== new Set(extras).size
    )
        return null;
    const inputCols = [mapping.prompt, ...extras];
    let contacts = 0;
    const changed = new Set<number>();
    if (
        !roles.every(
            (role) =>
                (role === "group" && mapping.group === independent) ||
                parsed.columns.includes(mapping[role]),
        ) ||
        (mapping.rejected && !parsed.columns.includes(mapping.rejected)) ||
        new Set(Object.values(mapping).filter(Boolean)).size !==
            (mapping.rejected ? 4 : 3)
    )
        return null;
    const skipped: { row: number; reason: string }[] = [];
    const candidates = new Map<string, Example[]>();
    const invalidPairs = new Map<number, string>();
    const skip = (row: number, reason: string) => skipped.push({ row, reason });
    for (const { row, data } of parsed.inputs) {
        if (!data) {
            skip(row, "Malformed record");
            continue;
        }
        const read = (name: string) =>
            Object.hasOwn(data, name) ? field(data[name]) : "";
        const originals = inputCols.map(read);
        const values = originals.map(maskContact);
        if (values.some((v, i) => v !== originals[i])) {
            contacts++;
            if (mask) changed.add(row);
        }
        const inputs = mask ? values : originals;
        const prompt = extras.length
            ? JSON.stringify(
                  Object.fromEntries(inputCols.map((k, i) => [k, inputs[i]])),
              )
            : inputs[0];
        const answer = read(mapping.answer),
            rejected = mapping.rejected ? read(mapping.rejected) : undefined,
            group =
                mapping.group === independent
                    ? normalizedValue(prompt)
                    : read(mapping.group);
        const fields = [prompt, answer, ...inputs, group];
        if (fields.some(missing)) {
            skip(row, "Missing value");
            continue;
        }
        if (
            prompt.length > 4000 ||
            answer.length > 1000 ||
            (mapping.group !== independent && group.length > 1000)
        ) {
            skip(row, "Field too long");
            continue;
        }
        if (fields.some((v) => contact.test(v) || sensitive.test(v))) {
            skip(row, "Possible contact or secret");
            continue;
        }
        if (fields.some((v) => control.test(v))) {
            skip(row, "Unsupported character");
            continue;
        }
        // A missing alternative must not hide a conflicting approved label.
        // Compare all usable approvals before discarding invalid pairs.
        if (rejected !== undefined) {
            if (missing(rejected)) invalidPairs.set(row, "Missing value");
            else if (rejected.length > 1000)
                invalidPairs.set(row, "Field too long");
            else if (contact.test(rejected) || sensitive.test(rejected))
                invalidPairs.set(row, "Possible contact or secret");
            else if (control.test(rejected))
                invalidPairs.set(row, "Unsupported character");
            else if (
                normalizedValue(answer) === normalizedValue(rejected) ||
                sameJsonAnswer(answer, rejected)
            )
                invalidPairs.set(row, "Answers are identical");
        }
        const bucket = candidates.get(normalizedValue(prompt)) ?? [];
        bucket.push({
            row,
            prompt,
            answer,
            group,
            ...(rejected !== undefined ? { rejected } : {}),
        });
        candidates.set(normalizedValue(prompt), bucket);
    }
    const rows: Example[] = [];
    for (const bucket of candidates.values()) {
        const eligible = bucket.filter((r) => !invalidPairs.has(r.row));
        const first = eligible[0];
        if (
            bucket.some(
                (r) =>
                    r.answer !== bucket[0].answer ||
                    r.group !== bucket[0].group,
            ) ||
            eligible.some((r) => r.rejected !== first.rejected)
        ) {
            for (const r of bucket) skip(r.row, "Conflicting answer or group");
            continue;
        }
        for (const r of bucket) {
            const reason = invalidPairs.get(r.row);
            if (reason) skip(r.row, reason);
        }
        if (!first) continue;
        // Apply exclusions after deduplication so a duplicate can never
        // silently reintroduce an example the reviewer just removed.
        if (excluded.has(first.row)) skip(first.row, "Excluded by you");
        else rows.push(first);
        for (const r of eligible.slice(1)) skip(r.row, "Duplicate question");
    }
    // The first valid pair can come later than a missing alternative.
    rows.sort((a, b) => a.row - b.row);
    skipped.sort((a, b) => a.row - b.row);
    // Additional fields can leak a renamed copy of the answer into the model input.
    // Compare the final, retained rows only. Never inspect an unselected column.
    let copies: string[] = [];
    if (
        extras.length &&
        rows.length >= 3 &&
        new Set(rows.map((r) => normalizedValue(r.answer))).size > 1
    ) {
        copies = [...extras];
        for (const row of rows) {
            const fields: Record<string, string> = JSON.parse(row.prompt);
            copies = copies.filter(
                (column) =>
                    normalizedValue(fields[column]) ===
                    normalizedValue(row.answer),
            );
            if (!copies.length) break;
        }
    }
    return {
        copies,
        rows,
        skipped,
        contacts,
        masked: rows.filter((r) => changed.has(r.row)).length,
        groups: new Set(rows.map((r) => r.group)).size,
    };
}

/** Only suggest preferences when usable pairs cover at least half the usable
 * examples and leave enough independent groups to split. Recompute after mapping. */
export function pairCoverage(
    parsed: ParsedUpload,
    mapping: Mapping,
    excluded: ReadonlySet<number>,
    options: { extras?: string[]; mask?: boolean } = {},
) {
    const column = mapping.rejected || suggest(parsed.columns).rejected;
    if (!column || options.extras?.includes(column)) return null;
    const paired = cleanUpload(
        parsed,
        { ...mapping, rejected: column },
        excluded,
        options,
    );
    const supervised = cleanUpload(
        parsed,
        { ...mapping, rejected: "" },
        excluded,
        options,
    );
    if (!paired || !supervised) return null;
    return {
        column,
        pairs: paired.rows.length,
        examples: supervised.rows.length,
        preferAnswers:
            supervised.groups >= 3 &&
            (paired.groups < 3 ||
                paired.rows.length * 2 < supervised.rows.length),
    };
}

export async function hashGroup(group: string) {
    const data = await crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode("faraday-upload-v1\0" + group),
    );
    return [...new Uint8Array(data)]
        .map((b) => b.toString(16).padStart(2, "0"))
        .join("");
}

// Only send grouped aliases and reviewed fields. The raw file stays in this tab.
export async function projectRows(rows: Example[]) {
    const aliases = new Map<string, Promise<string>>();
    return Promise.all(
        rows.map(async (r) => {
            const alias = aliases.get(r.group) ?? hashGroup(r.group);
            aliases.set(r.group, alias);
            return { ...r, group: await alias };
        }),
    );
}

export function practiceOrders() {
    const cases = [
        "Order ID, Customer email, Question, Approved Answer, Notes",
    ];
    for (let n = 1; n <= 60; n++) {
        const condition = n % 2 ? "has an active hold" : "has no hold";
        cases.push(
            [
                n,
                "buyer@example.invalid",
                "  Order " + n + " " + condition + ". Reply hold or release.  ",
                n % 2 ? " hold " : " release ",
                "omit",
            ].join(","),
        );
    }
    cases.push(
        cases[1],
        "61,,Missing label,,",
        "62,,Email buyer@example.invalid,hold,",
        "63,,Check status,hold,",
        "63,,Check status,release,",
    );
    return cases.join("\n");
}

/** Deliberately synthetic. No user traffic or feedback is captured by this example. */
export function practiceFeedback() {
    const teams = ["access", "billing", "data"];
    const tickets = [
        [
            "My invitation expired",
            "I switched phones and cannot sign in",
            "My reset email never arrived",
            "Can you unlock my account?",
            "Single sign-on fails for our team",
            "My sign-in code is invalid",
            "I need an editor role",
            "Where do I change my password?",
            "I lost my security key",
            "Please revoke an old login",
            "Remove a former teammate from our workspace",
            "The login link takes me back to the login page",
            "Our administrator left and we need a new one",
            "Why does the app keep signing me out?",
            "My manager approved my permissions but I cannot open the project",
            "Can I sign in with my new work email?",
            "A teammate needs read-only permissions",
            "I need to set up two-factor authentication",
            "Inviting a new user fails",
            "I cannot log into the mobile app",
        ],
        [
            "We were charged twice",
            "Our renewal amount looks wrong",
            "Can I get a refund?",
            "Our card was declined",
            "How do I change the payment method?",
            "Please resend our receipt",
            "We need to update our tax number",
            "What is the annual price?",
            "When is our next payment due?",
            "We were billed after cancellation",
            "The discount was not applied",
            "I need to change our billing address",
            "We need a copy of last month's invoice",
            "Can we pay by bank transfer?",
            "How much does an extra seat cost?",
            "Our trial converted to a paid plan",
            "Please explain the credit on our statement",
            "Our subscription renewal failed",
            "Where can I see our outstanding balance?",
            "There is an unexpected fee on my bill",
        ],
        [
            "The export is missing rows",
            "The import stops after one page",
            "The CSV file has extra columns",
            "My spreadsheet uploaded twice",
            "A date changed during import",
            "My records are out of sync",
            "Some names have garbled characters",
            "Our file upload failed",
            "The JSON parser returns an error",
            "I need to restore deleted records",
            "Can I download the full table?",
            "Our most recent rows are missing",
            "The export contains duplicate entries",
            "How do I map the column headers?",
            "My timestamps have the wrong timezone",
            "Rows with empty fields fail validation",
            "I need to merge two datasets",
            "We cannot load this file type",
            "The imported table has the wrong delimiter",
            "Can I export all of our records as JSON?",
        ],
    ];
    return JSON.stringify(
        tickets.flatMap((messages, team) =>
            messages.map((message, i) => ({
                id: team * messages.length + i + 1,
                prompt:
                    "Route this ticket to access, billing or data. Return the team name only.\n" +
                    message,
                chosen: teams[team],
                rejected: teams[(team + 1 + (i % 2)) % teams.length],
            })),
        ),
    );
}

// A flat file, with no hand-written question or synthetic answer at import time.
export function practiceStock() {
    const rows = ["Case ID,Item,Available,Requested,Decision"];
    for (let n = 1; n <= 60; n++) {
        const requested = 12 + n * 2;
        const available = requested + [-4, 0, 5][n % 3];
        rows.push(
            [
                n,
                "Part " + n,
                available,
                requested,
                available >= requested ? "ship" : "hold",
            ].join(","),
        );
    }
    return rows.join("\n");
}
