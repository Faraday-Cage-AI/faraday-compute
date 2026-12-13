import { date, short } from "#lib/format/index.ts";
import type { FieldOption, FieldValues } from "#lib/forms/index.ts";
import type { EvaluationReport } from "#lib/features/evaluations/types.ts";
import type { Capability, Correction } from "./types.ts";

export type ReviewTab = "corrections" | "capabilities";
export type ReviewDecision = "approve" | "reject";

const text = (value: unknown) =>
    value === undefined || value === null ? "" : String(value);

/** What the Reviews filter matches for a correction. */
export function correctionFilterText(correction: Correction): string {
    const content = correction.content ?? {};
    return [
        content.lesson_key,
        content.workflow,
        correction.id,
        correction.status,
    ]
        .map(text)
        .join(" ");
}

/** What the Reviews filter matches for a lesson set. */
export function capabilityFilterText(capability: Capability): string {
    const content = capability.content ?? {};
    return [content.name, content.workflow, capability.id].map(text).join(" ");
}

/** The detail label of a lesson set version. */
export function capabilityLabel(capability: Capability): string {
    return `Lesson set · version ${text(capability.content?.version)}`;
}

/** The file name of a lesson set's exported bundle. */
export function bundleFilename(capability: Capability): string {
    const content = capability.content ?? {};
    return `${text(content.name)}-v${text(content.version)}.zip`;
}

const compareSnippet =
    "uv run faraday learn compare CAPABILITY_ID \\\n  suite.yaml targets.json --dry-run --max-requests 200\n\n# Review the preview, then use its plan_digest\nuv run faraday learn compare CAPABILITY_ID \\\n  suite.yaml targets.json --max-requests 200 \\\n  --approved-plan PLAN_DIGEST\nuv run faraday learn report REPORT_ID";

/** The CLI comparison workflow, for one lesson set when its ID is given. */
export function compareCommand(capabilityId?: string): string {
    return compareSnippet.replaceAll(
        "CAPABILITY_ID",
        capabilityId || "CAPABILITY_ID",
    );
}

export function approvedCorrections(
    corrections: readonly Correction[],
): Correction[] {
    return corrections.filter((c) => c.status === "approved");
}

/** The workflows of `corrections`, each once, in first-seen order. */
export function correctionWorkflows(
    corrections: readonly Correction[],
): string[] {
    return [...new Set(corrections.map((c) => text(c.content?.workflow)))];
}

export function correctionOptions(
    corrections: readonly Correction[],
): FieldOption[] {
    return corrections.map((c) => ({
        value: text(c.id),
        label: `${text(c.content?.lesson_key)} · ${text(c.content?.workflow)} · ${short(c.id)}`,
    }));
}

/** Saved comparison reports of one lesson set. */
export function capabilityReports(
    reports: readonly EvaluationReport[],
    capabilityId: string,
): EvaluationReport[] {
    return reports.filter((r) => r.capability_id === capabilityId);
}

/** Reports that allow activating the lesson set. */
export function eligibleReports(
    reports: readonly EvaluationReport[],
    capabilityId: string,
): EvaluationReport[] {
    return capabilityReports(reports, capabilityId).filter(
        (r) => r.activation_eligible,
    );
}

export function reportOptions(
    reports: readonly EvaluationReport[],
): FieldOption[] {
    return reports.map((r) => ({
        value: text(r.id),
        label: `${short(r.id)} · ${date(r.created_at)}`,
    }));
}

function withoutConfirmation(values: FieldValues): FieldValues {
    const body = { ...values };
    delete body.confirmed;
    return body;
}

/** The review request: digest, reviewer, an optional note and the decision. */
export function reviewBody(
    values: FieldValues,
    decision: ReviewDecision,
): FieldValues {
    return { ...withoutConfirmation(values), decision };
}

/** The activation request: digest, report ID and reviewer. */
export function activationBody(values: FieldValues): FieldValues {
    return withoutConfirmation(values);
}

/** The withdrawal request: reviewer and reason, for the reviewed digest. */
export function deactivationBody(
    values: FieldValues,
    capability: Capability,
): FieldValues {
    return { ...withoutConfirmation(values), digest: capability.digest };
}

/** The scope preview and active context request for a lesson set. */
export function contextBody(
    capability: Capability,
    values: FieldValues,
): FieldValues {
    return {
        name: capability.content?.name,
        workflow: capability.content?.workflow,
        ...values,
    };
}
