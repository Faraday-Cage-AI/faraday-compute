import { describe, expect, it } from "vitest";
import {
    captureFilename,
    contentLabel,
    credentialFieldUpdate,
    credentialFields,
    credentialRequest,
    replacementFields,
    replacementRequest,
    revocable,
    traceFieldLabels,
} from "./logic.ts";
import { capture, credential } from "./testing/fixtures.ts";

const base = {
    name: "order-service",
    project: "synthetic",
    workflow: "shipment-review",
    source_kind: "code",
    source_ref: "order-service",
    evidence_kind: "synthetic",
    expires_in_hours: 24,
    max_records: 1000,
    records_per_minute: 60,
};

describe("labels", () => {
    it("names content fields and says when only metadata is sent", () => {
        expect(traceFieldLabels(["input", "output", "calls", "outcomes"])).toBe(
            "Requests, Replies, Tool calls, Later outcomes",
        );
        expect(traceFieldLabels(["other"])).toBe("other");
        expect(contentLabel(capture())).toBe("Metadata only");
        expect(contentLabel(capture({ consent: { fields: ["input"] } }))).toBe(
            "Requests",
        );
        expect(captureFilename(credential())).toBe(
            "order-service-capture.json",
        );
    });

    it("only active and exhausted credentials can be revoked", () => {
        expect(revocable({ status: "active" })).toBe(true);
        expect(revocable({ status: "exhausted" })).toBe(true);
        expect(revocable({ status: "revoked" })).toBe(false);
        expect(revocable({ status: "expired" })).toBe(false);
    });
});

describe("credentialFields", () => {
    it("prefills the approver and ends with the method note", () => {
        const fields = credentialFields("operator@example.com");
        const approver = fields.find((f) => f.name === "approved_by");
        expect(approver?.value).toBe("operator@example.com");
        expect(fields.at(-1)).toMatchObject({ type: "note" });
        expect(fields.find((f) => f.name === "evidence_kind")?.value).toBe("");
    });
});

describe("credentialFieldUpdate", () => {
    it("hides content choices until content capture is on, then requires the permission fields", () => {
        const off = credentialFieldUpdate({ capture_content: false });
        expect(off.allow_input).toEqual({ hidden: true, required: false });
        expect(off.rights_ref).toEqual({ hidden: true, required: false });

        const on = credentialFieldUpdate({ capture_content: true });
        expect(on.allow_input).toEqual({ hidden: false, required: false });
        expect(on.training).toEqual({ hidden: false, required: false });
        for (const name of [
            "retention_days",
            "rights_ref",
            "approved_by",
            "redaction_ref",
        ])
            expect(on[name]).toEqual({ hidden: false, required: true });
    });
});

describe("credentialRequest", () => {
    it("sends a metadata-only capture without consent", () => {
        expect(
            credentialRequest(
                { ...base, capture_content: false },
                "synthetic",
                "req-1",
            ),
        ).toEqual({
            request_id: "req-1",
            name: "order-service",
            capture: {
                project: "synthetic",
                workflow: "shipment-review",
                source_kind: "code",
                source_ref: "order-service",
                evidence_kind: "synthetic",
            },
            expires_in_hours: 24,
            max_records: 1000,
            records_per_minute: 60,
        });
    });

    it("adds the selected content and its data permission for the tenant", () => {
        const body = credentialRequest(
            {
                ...base,
                capture_content: true,
                allow_input: true,
                allow_output: false,
                allow_calls: true,
                allow_outcomes: true,
                retention_days: 3,
                rights_ref: "DPA-7",
                approved_by: "ada@example.com",
                redaction_ref: "RR-2",
                training: true,
            },
            "synthetic",
            "req-2",
        );
        expect(body.capture.consent).toEqual({
            fields: ["input", "calls", "outcomes"],
            retention_days: 3,
            redaction_ref: "RR-2",
            policy: {
                tenant: "synthetic",
                project: "synthetic",
                principals: ["ada@example.com"],
                approved_by: "ada@example.com",
                rights_ref: "DPA-7",
                allowed_uses: ["training", "evaluation"],
            },
        });

        const reference = credentialRequest(
            { ...base, capture_content: true, allow_output: true },
            "synthetic",
            "req-3",
        );
        expect(
            (
                reference.capture.consent as {
                    policy: { allowed_uses: string[] };
                }
            ).policy.allowed_uses,
        ).toEqual(["reference"]);
    });

    it("refuses content capture without a content field", () => {
        expect(() =>
            credentialRequest(
                { ...base, capture_content: true },
                "synthetic",
                "req-4",
            ),
        ).toThrow(
            "Select at least one content field, or turn content capture off.",
        );
    });
});

describe("replacement", () => {
    it("suggests a replacement name and shows the copied policy read-only", () => {
        const record = credential({ name: "a".repeat(60) });
        const fields = replacementFields(record);
        expect(fields[0].value).toBe(`${"a".repeat(51)}-replacement`);
        const note = fields.find((f) => f.name === "replacement_note");
        expect(note?.label).toBe(
            "synthetic / shipment-review · 1000 new records · 60 per minute. The old credential remains active until you revoke it.",
        );
        expect(
            fields.find((f) => f.name === "replacement_capture"),
        ).toMatchObject({
            readonly: true,
            value: record.capture,
            advanced: "Capture policy copied to the replacement",
        });
    });

    it("keeps the old policy and limits and takes only the name and expiry", () => {
        const record = credential();
        expect(
            replacementRequest(
                record,
                {
                    name: "order-service-replacement",
                    expires_in_hours: 48,
                    replacement_capture: { tampered: true },
                },
                "req-5",
            ),
        ).toEqual({
            request_id: "req-5",
            name: "order-service-replacement",
            capture: record.capture,
            expires_in_hours: 48,
            max_records: 1000,
            records_per_minute: 60,
        });
    });
});
