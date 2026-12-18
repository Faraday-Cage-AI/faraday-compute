import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import {
    confirmation,
    reviewerField,
    scopeField,
    slugField,
    type FieldSpec,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import {
    activationBody,
    approvedCorrections,
    contextBody,
    correctionOptions,
    correctionWorkflows,
    deactivationBody,
    eligibleReports,
    reportOptions,
    reviewBody,
    type ReviewDecision,
} from "./logic.ts";
import { openCapability, openCorrection } from "./open.ts";
import type { Capability, CapabilityLesson, Correction } from "./types.ts";

/** Shows the record again after a change: reloads the open view or reopens it. */
export type Reopen = () => Promise<void>;

export interface ContextResult {
    lessons?: CapabilityLesson[];
    [key: string]: unknown;
}

async function showReviews(studio: Studio): Promise<void> {
    if (studio.page !== "reviews") await goto(resolve("/(app)/reviews"));
}

const answerFields: FieldSpec[] = [
    ["input", "Input"],
    ["original_output", "Original answer"],
    ["corrected_output", "Corrected answer"],
    ["lesson", "Lesson"],
    ["reason", "Reason"],
].map(([name, label]) => ({
    name,
    label,
    type: "textarea",
    required: true,
    rows: 3,
    maxLength: 32000,
}));

export const correctionFields: readonly FieldSpec[] = [
    slugField("workflow", "Workflow"),
    slugField("lesson_key", "Lesson key"),
    scopeField,
    ...answerFields,
    {
        name: "source_ref",
        label: "Source reference",
        required: true,
        maxLength: 1000,
    },
    {
        name: "submitted_by",
        label: "Submitted by",
        required: true,
        maxLength: 160,
    },
];

/** Opens the form that records a correction for review. */
export function newCorrection(studio: Studio): boolean {
    return studio.openForm({
        title: "Record correction",
        description:
            "Record the changed answer, the reason and where the lesson applies.",
        fields: correctionFields,
        submitLabel: "Record correction",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            const correction = await studio.post<Correction>(
                "/v1/learning/corrections",
                values,
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            await showReviews(studio);
            if (studio.epoch !== epoch) return;
            openCorrection(studio, correction);
            studio.notify("Correction recorded. Review is pending.");
        },
    });
}

/** Opens the form that builds a draft lesson set from approved corrections. */
export function buildCapability(studio: Studio): boolean {
    const approved = approvedCorrections(studio.corrections);
    if (!approved.length) {
        studio.notify(
            "Approve at least one correction before building a lesson set.",
        );
        return false;
    }
    return studio.openForm({
        title: "Build lesson set",
        description:
            "Select approved corrections from one workflow. Building creates a draft version.",
        fields: [
            slugField("name", "Lesson set name"),
            {
                name: "workflow",
                label: "Workflow",
                required: true,
                options: correctionWorkflows(approved),
            },
            {
                name: "correction_ids",
                label: "Approved corrections",
                type: "choices",
                options: correctionOptions(approved),
            },
        ],
        submitLabel: "Build version",
        onSubmit: async (values) => {
            const ids = values.correction_ids;
            if (!Array.isArray(ids) || !ids.length)
                throw new Error("Select at least one approved correction.");
            const epoch = studio.epoch;
            const capability = await studio.post<Capability>(
                "/v1/learning/capabilities",
                values,
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            studio.reviewTab = "capabilities";
            await showReviews(studio);
            if (studio.epoch !== epoch) return;
            openCapability(studio, capability);
            studio.notify("Draft lesson set created.");
        },
    });
}

/** Opens the approval or rejection of a correction's displayed digest. */
export function reviewCorrection(
    studio: Studio,
    correction: Correction,
    decision: ReviewDecision,
    reopen: Reopen,
): boolean {
    const approve = decision === "approve";
    const title = approve ? "Approve correction" : "Reject correction";
    return studio.openForm({
        title,
        description: `Reviewing ${correction.content?.lesson_key ?? ""}. The decision applies to the displayed content digest.`,
        fields: [
            {
                name: "digest",
                label: "Correction digest",
                value: correction.digest ?? "",
                readonly: true,
                required: true,
            },
            reviewerField,
            {
                name: "note",
                label: "Review note",
                type: "textarea",
                maxLength: 2000,
            },
            confirmation(
                approve
                    ? "I reviewed the input, changed answer, lesson and scope."
                    : "I reviewed this correction and want to reject it.",
            ),
        ],
        submitLabel: title,
        danger: !approve,
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            await studio.post(
                `/v1/learning/corrections/${encodeURIComponent(String(correction.id))}/review`,
                reviewBody(values, decision),
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            await reopen();
            studio.notify(`Correction ${approve ? "approved" : "rejected"}.`);
        },
    });
}

/**
 * Opens the scope preview of this version, or with `active` the context the current
 * active version returns. Neither activates anything. `show` receives the result.
 */
export function previewCapability(
    studio: Studio,
    capability: Capability,
    active: boolean,
    show: (result: ContextResult) => void,
): boolean {
    return studio.openForm({
        title: active ? "Resolve active context" : "Preview scoped lessons",
        description: active
            ? "Returns matching lessons from the current active version."
            : "Inspect this version without activating it.",
        fields: [scopeField],
        submitLabel: active ? "Resolve context" : "Preview lessons",
        onSubmit: async (values) => {
            const result = await studio.post<ContextResult>(
                active
                    ? "/v1/learning/context"
                    : `/v1/learning/capabilities/${encodeURIComponent(String(capability.id))}/preview`,
                contextBody(capability, values),
            );
            show(result);
        },
    });
}

/** Opens the activation review, which needs a passing comparison report. */
export function activateCapability(
    studio: Studio,
    capability: Capability,
    reopen: Reopen,
): boolean {
    const eligible = eligibleReports(studio.reports, String(capability.id));
    if (!eligible.length) {
        studio.notify(
            "No eligible report. Run a passing HTTP comparison on customer-labeled cases first.",
            true,
        );
        return false;
    }
    const content = capability.content ?? {};
    return studio.openForm({
        title: "Activate lesson set",
        description: `Activate ${content.name ?? ""} v${content.version ?? ""}. This replaces the active version of this lesson set.`,
        fields: [
            {
                name: "digest",
                label: "Version digest",
                value: capability.digest ?? "",
                readonly: true,
                required: true,
            },
            {
                name: "report_id",
                label: "Passing comparison report",
                required: true,
                options: reportOptions(eligible),
            },
            reviewerField,
            confirmation(
                "I reviewed this version and its customer evaluation evidence.",
            ),
        ],
        submitLabel: "Activate version",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            await studio.post(
                `/v1/learning/capabilities/${encodeURIComponent(String(capability.id))}/activate`,
                activationBody(values),
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            await reopen();
            studio.notify("Lesson set activated.");
        },
    });
}

/** Opens the withdrawal of the active version, which needs a reason. */
export function deactivateCapability(
    studio: Studio,
    capability: Capability,
    reopen: Reopen,
): boolean {
    const content = capability.content ?? {};
    return studio.openForm({
        title: "Withdraw lesson set",
        description: `Stop returning guidance from ${content.name ?? ""} v${content.version ?? ""}. History is retained.`,
        fields: [
            reviewerField,
            {
                name: "reason",
                label: "Reason",
                type: "textarea",
                required: true,
            },
            confirmation("I want to withdraw this active version."),
        ],
        submitLabel: "Withdraw version",
        danger: true,
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            await studio.post(
                `/v1/learning/capabilities/${encodeURIComponent(String(capability.id))}/deactivate`,
                deactivationBody(values, capability),
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            await reopen();
            studio.notify("Lesson set withdrawn.");
        },
    });
}
