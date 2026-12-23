/** JSON exports must not silently overwrite a target or a nested message role.
 * Scan only validated JSON. Each object has its own set of decoded keys. */
function checkKeys(text: string) {
    const objects: Set<string>[] = [];
    for (const [token] of text.matchAll(/"(?:[^"\\]|\\.)*"\s*:?|[{}]/g)) {
        if (token === "{") objects.push(new Set());
        else if (token === "}") objects.pop();
        else if (token.endsWith(":")) {
            const name: string = JSON.parse(token.slice(0, -1));
            const scope = objects[objects.length - 1];
            if (scope.has(name))
                throw new Error("Use distinct JSON keys in each object.");
            scope.add(name);
        }
    }
}

// Keep the original type alongside any number converted to its source
// spelling. A symbol survives a row spread without becoming a column or
// entering JSON requests, even when a file uses the same field name.
const numericFields = Symbol("numeric fields");
type Row = Record<string, unknown> & { [numericFields]?: Set<string> };
export function isTextCell(row: Row | null, column: string) {
    return (
        typeof row?.[column] === "string" && !row[numericFields]?.has(column)
    );
}

// Preserve numeric IDs and answers exactly as exported. On older browsers
// without reviver source text, skip unsafe numbers instead of rounding them.
export function parseRecord(text: string): unknown {
    const parsed: unknown = JSON.parse(
        text,
        function (
            this: Row,
            key: string,
            value: unknown,
            context?: { source?: string },
        ) {
            if (typeof value !== "number") return value;
            if (!Array.isArray(this))
                (this[numericFields] ??= new Set()).add(key);
            return (
                context?.source ??
                (Number.isSafeInteger(value) ? String(value) : null)
            );
        },
    );
    checkKeys(text);
    return parsed;
}

// The reviewed upload API compares JSON object answers independent of key
// order. Preserve the difference between a string and a numeric answer.
function canonical(text: string): string {
    const json: string = JSON.parse(
        text,
        (_key, value: unknown, context?: { source?: string }) => {
            if (typeof value === "number")
                return context?.source ?? JSON.stringify(value);
            if (Array.isArray(value)) return "[" + value.join(",") + "]";
            if (value && typeof value === "object") {
                const record = value as Record<string, string>;
                return (
                    "{" +
                    Object.keys(record)
                        .sort()
                        .map((k) => JSON.stringify(k) + ":" + record[k])
                        .join(",") +
                    "}"
                );
            }
            return JSON.stringify(value);
        },
    );
    checkKeys(text);
    return json;
}

export function sameJsonAnswer(left: string, right: string) {
    if (!"{[".includes(left[0]) || !"{[".includes(right[0])) return false;
    try {
        return canonical(left) === canonical(right);
    } catch {
        // Non-JSON targets use the ordinary text comparison.
        return false;
    }
}

function record(value: unknown): Row | null {
    return value !== null && typeof value === "object" && !Array.isArray(value)
        ? (value as Row)
        : null;
}

function chat(messages: unknown, row: number) {
    const invalid = new Error(
        "Row " +
            row +
            " needs alternating text messages ending in an assistant answer. Review tool calls as traces and transcribe media first.",
    );
    if (
        !Array.isArray(messages) ||
        messages.length < 2 ||
        messages.length > 128
    )
        throw invalid;
    const turns: { role: string; content: string }[] = [];
    for (const message of messages) {
        const turn = record(message);
        if (!turn || Object.keys(turn).length !== 2) throw invalid;
        const { role, content } = turn;
        const expected = turns.at(-1)?.role === "user" ? "assistant" : "user";
        if (
            typeof role !== "string" ||
            (role !== expected && !(role === "system" && !turns.length)) ||
            typeof content !== "string" ||
            !content.trim()
        )
            throw invalid;
        turns.push({ role, content: content.trim() });
    }
    const target = turns.pop()!;
    if (target.role !== "assistant") throw invalid;
    return {
        context: turns,
        answer: target.content,
        prompt:
            turns.length === 1
                ? turns[0].content
                : turns
                      .map(({ role, content }) => role + ": " + content)
                      .join("\n"),
    };
}

/** The final assistant turn is the only target. Do not flatten a tool call,
 * ignore extra content, or pair replies to different conversation histories. */
export function trainingRecord(
    value: unknown,
    row: number,
    isTrainingField: (key: string) => boolean,
): Row | null {
    const data = record(value);
    if (!data) return null;
    const messages = Object.hasOwn(data, "messages");
    const paired = Array.isArray(data.chosen) || Array.isArray(data.rejected);
    if (!messages && !paired) return data;
    if (
        (messages && paired) ||
        Object.keys(data).some(
            (k) =>
                !(paired && (k === "chosen" || k === "rejected")) &&
                isTrainingField(k),
        )
    )
        throw new Error(
            "Row " +
                row +
                " mixes chat history with labeled fields. Choose one format.",
        );
    const target = chat(messages ? data.messages : data.chosen, row);
    if (paired) {
        const other = chat(data.rejected, row);
        if (JSON.stringify(target.context) !== JSON.stringify(other.context))
            throw new Error(
                "Row " +
                    row +
                    " needs matching chosen and rejected conversation histories.",
            );
        return {
            ...data,
            prompt: target.prompt,
            chosen: target.answer,
            rejected: other.answer,
        };
    }
    const result: Row = {
        ...data,
        prompt: target.prompt,
        answer: target.answer,
    };
    delete result.messages;
    return result;
}
