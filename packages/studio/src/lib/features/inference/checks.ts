/** Only schema names and public categories can leave the editor. */
export const kinds = {
    text: "Nonempty text",
    integer: "Whole number",
    count: "Nonnegative count",
    number: "Number",
    boolean: "True or false",
    object: "Object",
    array: "List",
} as const;

export type Field = { name: string; kind: keyof typeof kinds };
export type Rule = {
    mode: "json" | "labels" | "order_release" | "off";
    fields: Record<string, Field["kind"]>;
    labels: string[];
};
export type Counts = {
    requests: number;
    checked: number;
    flagged: number;
    caught: number;
    missed: number;
    false_alarms: number;
    correct_passes: number;
};
export const issues = {
    invalid_json: "Invalid JSON",
    not_object: "Expected a JSON object",
    missing_field: "Missing field",
    wrong_type: "Invalid value",
    unexpected_label: "Unexpected label",
    wrong_order_decision: "Incorrect ship or hold decision",
} as const;

export type Issue = { issue: keyof typeof issues; field: string | null };
export type Reason = Issue & { count: number };
export type Flag = Issue & {
    trace_id: string;
    request_id: string;
    reviewable: boolean;
    grade: "correct" | "incorrect" | "ungraded";
};
export type Result = {
    current: Counts;
    previous: Counts;
    reasons: Reason[];
    flags: Flag[];
};
export type CheckReport = {
    endpoint: string;
    endpoint_digest: string;
    scope: "available" | "capture_off" | "output_denied" | "evaluation_denied";
    settings: { revision: number; rule: Rule };
    results: Result;
};
export type Preview = {
    report: CheckReport;
    approval_digest: string;
    model_requests: 0;
};
export type Example = {
    synthetic: true;
    model_requests: 0;
    rule: Rule;
    results: Counts;
    reasons: Reason[];
};

export function reason(x: Issue) {
    return issues[x.issue] + (x.field ? " · " + x.field : "");
}

export function describe(rule: Rule) {
    if (rule.mode === "off") return "Off";
    if (rule.mode === "order_release") return "Order release · stock and QA";
    if (rule.mode === "labels") return rule.labels.join(" / ");
    const fields = Object.entries(rule.fields).map(
        ([key, v]) => key + " (" + kinds[v].toLowerCase() + ")",
    );
    return "JSON object" + (fields.length ? " · " + fields.join(", ") : "");
}

function validName(s: string) {
    return (
        /^[A-Za-z][A-Za-z0-9_-]{0,39}$/.test(s) &&
        !/password|passwd|secret|token|authorization|cookie|credential|api.?key|^(sk-|gh[pousr]_|AKIA)/i.test(
            s,
        )
    );
}
function fieldType(value: unknown): Field["kind"] {
    if (typeof value === "boolean") return "boolean";
    if (typeof value === "number" && Number.isFinite(value))
        return Number.isInteger(value) ? "integer" : "number";
    if (typeof value === "string" && value.trim()) return "text";
    if (Array.isArray(value)) return "array";
    if (value && typeof value === "object") return "object";
    throw new Error("Use nonempty example values for each field.");
}
export function inferFields(text: string): Field[] {
    let parsed: unknown;
    try {
        parsed = JSON.parse(text);
    } catch {
        throw new Error("Paste a JSON object with double-quoted field names.");
    }
    if (!parsed || Array.isArray(parsed) || typeof parsed !== "object")
        throw new Error("Use a JSON object.");
    const keys = Object.keys(parsed);
    if (!keys.length || keys.length > 16 || !keys.every(validName))
        throw new Error(
            "Use 1–16 public field names, with letters, numbers, hyphens or underscores.",
        );
    return Object.entries(parsed).map(([name, value]) => ({
        name,
        kind: fieldType(value),
    }));
}

export function draftRule(
    mode: Rule["mode"],
    fields: Field[],
    labels: string,
): Rule {
    if (mode === "off" || mode === "order_release")
        return { mode, fields: {}, labels: [] };
    const entries =
        mode === "labels"
            ? labels.split(/[,\n]/).map((s) => s.trim())
            : fields.map((f) => f.name.trim());
    if (mode === "labels" && (entries.length < 2 || entries.length > 20))
        throw new Error("Enter 2–20 allowed labels.");
    if (!entries.every(validName))
        throw new Error(
            "Use short public names starting with a letter. Only letters, numbers, underscores and hyphens are allowed.",
        );
    if (new Set(entries).size !== entries.length)
        throw new Error("Each name must be unique.");
    if (mode === "labels") return { mode, fields: {}, labels: entries };
    if (fields.length > 16) throw new Error("Use up to 16 fields.");
    return {
        mode,
        fields: Object.fromEntries(fields.map((f) => [f.name.trim(), f.kind])),
        labels: [],
    };
}

export function sameRule(left: Rule, right: Rule) {
    return (
        left.mode === right.mode &&
        JSON.stringify(left.labels) === JSON.stringify(right.labels) &&
        Object.keys(left.fields).length === Object.keys(right.fields).length &&
        Object.entries(left.fields).every(
            ([key, kind]) =>
                Object.hasOwn(right.fields, key) && right.fields[key] === kind,
        )
    );
}
