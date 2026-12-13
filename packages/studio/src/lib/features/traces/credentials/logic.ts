import {
    slugField,
    type FieldPatch,
    type FieldSpec,
    type FieldValues,
    type FormValues,
} from "#lib/forms/index.ts";
import type { TraceCapturePolicy, TraceCredential } from "../types.ts";

const contentNames = ["input", "output", "calls", "outcomes"] as const;

const fieldLabels: Record<string, string> = {
    input: "Requests",
    output: "Replies",
    calls: "Tool calls",
    outcomes: "Later outcomes",
};

/** The content a capture policy allows, such as "Requests, Replies". */
export function traceFieldLabels(fields: readonly string[]): string {
    return fields.map((name) => fieldLabels[name] || name).join(", ");
}

/** The content a credential may send, or "Metadata only". */
export function contentLabel(capture: TraceCapturePolicy): string {
    return capture.consent
        ? traceFieldLabels(capture.consent.fields)
        : "Metadata only";
}

/** The file a credential's capture policy downloads as. */
export const captureFilename = (record: Pick<TraceCredential, "name">) =>
    `${record.name}-capture.json`;

/** Whether a credential can still be revoked. */
export const revocable = (record: Pick<TraceCredential, "status">) =>
    record.status === "active" || record.status === "exhausted";

const expiresField: FieldSpec = {
    name: "expires_in_hours",
    label: "Expires after (hours)",
    type: "number",
    value: 24,
    min: 1,
    max: 720,
    required: true,
};

/** Fields shown only while content capture is on. */
const contentFields = [
    "allow_input",
    "allow_output",
    "allow_calls",
    "allow_outcomes",
    "retention_days",
    "rights_ref",
    "approved_by",
    "redaction_ref",
    "training",
];

/** Content fields that become required once content capture is on. */
const requiredContentFields = new Set([
    "retention_days",
    "rights_ref",
    "approved_by",
    "redaction_ref",
]);

/** The new application credential form. `approvedBy` prefills the approver, such as the signed-in email. */
export function credentialFields(approvedBy = ""): FieldSpec[] {
    return [
        slugField("name", "Application name"),
        slugField("project", "Project"),
        slugField("workflow", "Workflow"),
        {
            name: "source_kind",
            label: "Source",
            options: ["application", "code", "erp", "inference"],
            value: "code",
            required: true,
        },
        {
            name: "source_ref",
            label: "Service reference",
            placeholder: "order-service",
            maxLength: 1000,
            required: true,
            hint: "A stable service name. Keep individual request IDs in trace metadata.",
        },
        {
            name: "evidence_kind",
            label: "Data origin",
            options: [
                { value: "", label: "Choose data origin" },
                "synthetic",
                "customer",
            ],
            value: "",
            required: true,
        },
        expiresField,
        {
            name: "max_records",
            label: "Maximum captured records",
            type: "number",
            value: 1000,
            min: 1,
            max: 10000,
            required: true,
        },
        {
            name: "records_per_minute",
            label: "Captured records per minute",
            type: "number",
            value: 60,
            min: 1,
            max: 1000,
            required: true,
        },
        {
            name: "capture_content",
            label: "Allow selected content after a data review",
            type: "checkbox",
        },
        { name: "allow_input", label: "Requests", type: "checkbox" },
        { name: "allow_output", label: "Replies", type: "checkbox" },
        { name: "allow_outcomes", label: "Later outcomes", type: "checkbox" },
        {
            name: "allow_calls",
            label: "Tool arguments and results",
            type: "checkbox",
        },
        {
            name: "retention_days",
            label: "Keep selected content for (days)",
            type: "number",
            value: 1,
            min: 1,
            max: 30,
        },
        {
            name: "rights_ref",
            label: "Data permission reference",
            maxLength: 1000,
        },
        {
            name: "approved_by",
            label: "Data permission approved by",
            value: approvedBy,
            maxLength: 160,
        },
        {
            name: "redaction_ref",
            label: "Redaction review reference",
            maxLength: 1000,
        },
        {
            name: "training",
            label: "Permission also covers training and evaluation after human review",
            type: "checkbox",
        },
        {
            name: "method_note",
            type: "note",
            label: "Trace captures and outcomes share the record limits. With content off, records are retained for seven days. A credential does not open a network route. For a company-protected URL, your administrator must also approve machine access. This does not enable a live ERP connection or customer-data rollout.",
        },
    ];
}

/** Shows the content choices and data permission fields only while content capture is on. */
export function credentialFieldUpdate(
    values: FormValues,
): Record<string, FieldPatch> {
    const enabled = values.capture_content === true;
    return Object.fromEntries(
        contentFields.map((name) => [
            name,
            {
                hidden: !enabled,
                required: enabled && requiredContentFields.has(name),
            },
        ]),
    );
}

/**
 * The `POST /v1/trace-credentials` body. `requestId` stays the same for every submission
 * of one form opening, so a retried request cannot issue a second credential.
 */
export function credentialRequest(
    values: FieldValues,
    tenant: string,
    requestId: string,
) {
    const capture: Record<string, unknown> = Object.fromEntries(
        [
            "project",
            "workflow",
            "source_kind",
            "source_ref",
            "evidence_kind",
        ].map((key) => [key, values[key]]),
    );
    if (values.capture_content) {
        const fields = contentNames.filter((key) => values[`allow_${key}`]);
        if (!fields.length)
            throw new Error(
                "Select at least one content field, or turn content capture off.",
            );
        capture.consent = {
            fields,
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
        };
    }
    return {
        request_id: requestId,
        name: values.name,
        capture,
        expires_in_hours: values.expires_in_hours,
        max_records: values.max_records,
        records_per_minute: values.records_per_minute,
    };
}

/** The replacement form: a new name and expiry, with the old policy shown read-only. */
export function replacementFields(record: TraceCredential): FieldSpec[] {
    return [
        slugField(
            "name",
            "Application name",
            `${record.name.slice(0, 51)}-replacement`,
        ),
        expiresField,
        {
            name: "replacement_note",
            type: "note",
            label: `${record.capture.project} / ${record.capture.workflow} · ${record.max_records} new records · ${record.records_per_minute} per minute. The old credential remains active until you revoke it.`,
        },
        {
            name: "replacement_capture",
            label: "Capture policy",
            type: "json",
            value: record.capture,
            readonly: true,
            rows: 8,
            advanced: "Capture policy copied to the replacement",
        },
    ];
}

/** The `POST /v1/trace-credentials` body of a replacement with the old credential's policy and limits. */
export function replacementRequest(
    record: TraceCredential,
    values: FieldValues,
    requestId: string,
) {
    return {
        request_id: requestId,
        name: values.name,
        capture: record.capture,
        expires_in_hours: values.expires_in_hours,
        max_records: record.max_records,
        records_per_minute: record.records_per_minute,
    };
}
