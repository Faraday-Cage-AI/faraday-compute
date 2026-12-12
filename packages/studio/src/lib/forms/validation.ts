import { labelStatus } from "#lib/format/index.ts";
import type { FieldSpec } from "./fields.ts";

/** Forms whose validation locations map to field names in their own way. */
export type FormKind = "managed-run" | "trace-credential" | "provider-setup";

export type IssueLocation = readonly (string | number)[];

export interface FieldIssue {
    loc: IssueLocation;
    msg: string;
}

/** The form field name a validation location points at. */
export function issueFieldName(loc: IssueLocation, kind?: FormKind): string {
    const parts = loc.filter((x) => x !== "body");
    if (kind === "managed-run" && parts[0] === "source") return "source";
    if (kind === "trace-credential" && parts[0] === "capture")
        return String(parts.at(-1));
    return kind === "provider-setup" && parts[0] === "targets"
        ? `${parts[2]}_${parts[1]}`
        : parts.join(".");
}

function fieldFor(
    loc: IssueLocation,
    fields: readonly FieldSpec[],
    kind?: FormKind,
): FieldSpec | undefined {
    const name = issueFieldName(loc, kind);
    return fields.find((f) => f.name === name);
}

/** The label of the field a validation location points at, for error messages. */
export function issueLabel(
    loc: IssueLocation,
    fields: readonly FieldSpec[],
    kind?: FormKind,
): string {
    const f = fieldFor(loc, fields, kind);
    let group = f?.group;
    let title = f?.label;
    if (f?.type === "choices") {
        // A "choices" field with several checkboxes has no single label, so it uses the
        // location. With one checkbox, the label is that option inside the field's legend.
        const only = f.options?.length === 1 ? f.options[0] : undefined;
        group = f.label;
        title = typeof only === "object" ? only.label : undefined;
    }
    title = title?.trim();
    if (title) return [group, title].filter(Boolean).join(" · ");
    return loc.length
        ? loc
              .map((x) => (typeof x === "number" ? x + 1 : labelStatus(x)))
              .join(" → ")
        : "Configuration";
}

/** One "<label>: <message>" line per issue. */
export function formatIssues(
    issues: readonly FieldIssue[],
    fields: readonly FieldSpec[],
    kind?: FormKind,
): string {
    return issues
        .map((issue) => `${issueLabel(issue.loc, fields, kind)}: ${issue.msg}`)
        .join("\n");
}

/**
 * The first field with an issue that is present and enabled, to focus. `advanced` says
 * whether the form must open its advanced section to show it.
 */
export function firstInvalidField(
    issues: readonly FieldIssue[],
    fields: readonly FieldSpec[],
    kind?: FormKind,
    isDisabled: (name: string) => boolean = () => false,
): { name: string; advanced: boolean } | null {
    for (const issue of issues) {
        const f = fieldFor(issue.loc, fields, kind);
        if (f && !isDisabled(f.name))
            return { name: f.name, advanced: Boolean(f.advanced) };
    }
    return null;
}
