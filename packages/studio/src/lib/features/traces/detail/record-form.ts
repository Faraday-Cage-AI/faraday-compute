import {
    slugField,
    type FieldPatch,
    type FieldSpec,
    type FieldValues,
    type FormValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { openTrace } from "../open.ts";
import type { TraceDetail } from "./types.ts";

/** Fields shown only while content capture is on. */
const captureFields = [
    "input",
    "output",
    "calls",
    "allow_outcomes",
    "rights_ref",
    "approved_by",
    "redaction_ref",
    "retention_days",
    "training",
];

/** Capture fields that become required once content capture is on. */
const requiredCaptureFields = new Set([
    "rights_ref",
    "approved_by",
    "redaction_ref",
    "retention_days",
]);

/** The fields of "Record a trace". `approvedBy` prefills the approver. */
export function recordTraceFields(approvedBy = ""): FieldSpec[] {
    return [
        slugField("workflow", "Workflow", "shipment-review"),
        slugField("project", "Project", "workflow-review"),
        {
            name: "source_kind",
            label: "Source",
            options: ["application", "erp", "code", "inference"],
            required: true,
        },
        {
            name: "source_ref",
            label: "Source reference",
            placeholder: "Request ID or reviewed export reference",
            required: true,
            maxLength: 1000,
        },
        {
            name: "evidence_kind",
            label: "Data origin",
            options: ["synthetic", "customer"],
            required: true,
        },
        {
            name: "capture_content",
            label: "I have permission to store the content fields below",
            type: "checkbox",
        },
        { name: "input", label: "Request", type: "textarea", maxLength: 16000 },
        {
            name: "allow_outcomes",
            label: "Allow later outcomes for this request",
            type: "checkbox",
        },
        {
            name: "output",
            label: "Recorded answer",
            type: "textarea",
            maxLength: 16000,
        },
        {
            name: "calls",
            label: "Recorded tool calls",
            type: "json",
            advanced: true,
            hint: "Optional array of name, description, arguments and result. Up to eight sequential calls.",
        },
        {
            name: "rights_ref",
            label: "Permission reference",
            hint: "Required when storing content. Use an approval record or data agreement.",
            maxLength: 1000,
        },
        {
            name: "approved_by",
            label: "Permission approved by",
            value: approvedBy,
            maxLength: 160,
        },
        {
            name: "redaction_ref",
            label: "Content redaction check",
            placeholder: "How secrets and private fields were removed",
            maxLength: 1000,
        },
        {
            name: "retention_days",
            label: "Keep content for (days)",
            type: "number",
            value: 7,
            min: 1,
            max: 30,
            required: true,
        },
        {
            name: "training",
            label: "Permission also covers training and evaluation after human review",
            type: "checkbox",
        },
    ];
}

/** Shows the content and permission fields only while content capture is on. */
export function recordTraceFieldUpdate(
    values: FormValues,
): Record<string, FieldPatch> {
    const enabled = values.capture_content === true;
    return Object.fromEntries(
        captureFields.map((name) => [
            name,
            {
                hidden: !enabled,
                disabled: !enabled,
                ...(requiredCaptureFields.has(name)
                    ? { required: enabled }
                    : {}),
            },
        ]),
    );
}

/**
 * The `POST /v1/traces` body. Without content capture only metadata is sent. Throws when
 * content is given without permission or permission lacks its references.
 */
export function recordTraceBody(
    values: FieldValues,
    tenant: string,
    traceId: string,
) {
    const content = Object.fromEntries(
        ["input", "output", "calls"]
            .filter((key) => values[key] !== undefined)
            .map((key) => [key, values[key]]),
    );
    const hasContent = Object.keys(content).length > 0;
    if (!values.capture_content && hasContent)
        throw new Error(
            "Approve content capture or clear the content fields. Metadata-only capture stores no request or answer.",
        );
    if (
        values.capture_content &&
        (!values.rights_ref ||
            !values.approved_by ||
            !values.redaction_ref ||
            (!hasContent && !values.allow_outcomes))
    )
        throw new Error(
            "Select content or later outcomes, and add the permission reference, approver and redaction check.",
        );
    const body: Record<string, unknown> = {
        trace_id: traceId,
        workflow: values.workflow,
        project: values.project,
        source_kind: values.source_kind,
        source_ref: values.source_ref,
        evidence_kind: values.evidence_kind,
    };
    if (values.capture_content)
        Object.assign(body, {
            content: hasContent ? content : null,
            consent: {
                fields: [
                    ...Object.keys(content),
                    ...(values.allow_outcomes ? ["outcomes"] : []),
                ],
                retention_days: values.retention_days,
                redaction_ref: values.redaction_ref,
                policy: {
                    tenant,
                    project: values.project,
                    principals: [values.approved_by],
                    approved_by: values.approved_by,
                    rights_ref: values.rights_ref,
                    allowed_uses: values.training
                        ? ["training", "evaluation"]
                        : ["reference"],
                },
            },
        });
    return body;
}

/** Opens "Record a trace". Returns false when the form did not open. */
export function openRecordTrace(studio: Studio): boolean {
    const traceId = crypto.randomUUID();
    return studio.openForm({
        title: "Record a trace",
        description:
            "Metadata is kept for seven days. Include content only with explicit permission.",
        fields: recordTraceFields(studio.session?.email ?? ""),
        update: recordTraceFieldUpdate,
        submitLabel: "Record trace",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            const record = await studio.post<TraceDetail>(
                "/v1/traces",
                recordTraceBody(
                    values,
                    studio.workspace?.tenant ?? "",
                    traceId,
                ),
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            openTrace(studio, { id: record.id });
            studio.notify(
                "Trace recorded. It has not been approved for training.",
            );
        },
    });
}
