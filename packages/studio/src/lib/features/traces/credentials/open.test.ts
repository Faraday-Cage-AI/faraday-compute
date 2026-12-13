import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    until,
    type Harness,
} from "#lib/test/studio-harness.ts";
import {
    newTraceCredential,
    openTraceConnection,
    openTraceCredential,
    replaceTraceCredential,
    revokeTraceCredential,
    takeIssuedCredential,
} from "./open.ts";
import { credential, issued, secret } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const form = undefined as unknown as HTMLFormElement;

const values = {
    name: "order-service",
    project: "synthetic",
    workflow: "shipment-review",
    source_kind: "code",
    source_ref: "order-service",
    evidence_kind: "synthetic",
    expires_in_hours: 24,
    max_records: 1000,
    records_per_minute: 60,
    capture_content: false,
};

function issuing(h: Harness, failRefresh = false) {
    h.route = async (path, options) => {
        if (path === "/v1/trace-credentials" && options.method === "POST")
            return h.response(201, issued());
        if (failRefresh && path === "/v1/traces")
            return h.response(500, { detail: "Unavailable" });
        if (path.endsWith("/revoke"))
            return h.response(200, credential({ status: "revoked" }));
        return h.normal(path);
    };
    return h;
}

const posted = (h: Harness, path: string) =>
    h.calls
        .filter((call) => call.path === path && call.options.method === "POST")
        .map((call) =>
            call.options.body === undefined
                ? undefined
                : JSON.parse(String(call.options.body)),
        );

describe("newTraceCredential", () => {
    it("issues with one request ID per opening and hands the secret to its view once", async () => {
        const h = issuing(connectHarness(createHarness()));
        newTraceCredential(h.studio);
        const request = h.studio.form!;
        expect(request.title).toBe("Connect an application");
        expect(request.kind).toBe("trace-credential");

        await request.onSubmit(values, form);
        await request.onSubmit(values, form);

        const bodies = posted(h, "/v1/trace-credentials");
        expect(bodies).toHaveLength(2);
        expect(bodies[0].request_id).toBe(bodies[1].request_id);
        expect(h.studio.detail).toEqual({
            key: "trace-credential-issued:cred-0001",
            title: "Save your application credential",
            label: "Application access",
            view: "trace-credential-issued",
            params: { id: "cred-0001" },
        });
        expect(JSON.stringify(h.studio.selected)).not.toContain(secret);
        expect(JSON.stringify(h.studio.traceCredentials)).not.toContain(secret);

        const handed = takeIssuedCredential(h.studio, "cred-0001");
        expect(handed?.token).toBe(secret);
        expect(takeIssuedCredential(h.studio, "cred-0001")).toBeNull();

        newTraceCredential(h.studio);
        await h.studio.form!.onSubmit(values, form);
        const reopened = posted(h, "/v1/trace-credentials");
        expect(reopened[2].request_id).not.toBe(bodies[0].request_id);
    });

    it("refuses content capture without content before sending", async () => {
        const h = issuing(connectHarness(createHarness()));
        newTraceCredential(h.studio);
        await expect(
            Promise.resolve(
                h.studio.form!.onSubmit(
                    { ...values, capture_content: true },
                    form,
                ),
            ),
        ).rejects.toThrow("Select at least one content field");
        expect(posted(h, "/v1/trace-credentials")).toEqual([]);
    });

    it("still shows the secret when the list refresh fails", async () => {
        const h = issuing(connectHarness(createHarness()), true);
        newTraceCredential(h.studio);
        await h.studio.form!.onSubmit(values, form);

        expect(h.studio.detail?.view).toBe("trace-credential-issued");
        await until(() => h.studio.notice.error);
        expect(h.studio.notice.message).toBe(
            "Credential created. Refresh the list to see its status.",
        );
    });

    it("does not hand a secret to a later connection", async () => {
        const h = issuing(connectHarness(createHarness()));
        newTraceCredential(h.studio);
        await h.studio.form!.onSubmit(values, form);
        h.studio.disconnect(false);
        expect(takeIssuedCredential(h.studio, "cred-0001")).toBeNull();
    });

    it("opens nothing while Studio is not connected", () => {
        const h = createHarness();
        h.studio.checkingSession = false;
        newTraceCredential(h.studio);
        expect(h.studio.form).toBeNull();
        expect(h.studio.connectDialogOpen).toBe(true);
    });
});

describe("replaceTraceCredential", () => {
    it("issues a credential with the old policy and limits", async () => {
        const h = issuing(connectHarness(createHarness()));
        const record = credential();
        replaceTraceCredential(h.studio, record);
        const request = h.studio.form!;
        expect(request.submitLabel).toBe("Create replacement");

        await request.onSubmit(
            { name: "order-service-replacement", expires_in_hours: 12 },
            form,
        );

        expect(posted(h, "/v1/trace-credentials")[0]).toMatchObject({
            name: "order-service-replacement",
            capture: record.capture,
            expires_in_hours: 12,
            max_records: 1000,
            records_per_minute: 60,
        });
        expect(h.studio.detail?.view).toBe("trace-credential-issued");
    });
});

describe("revokeTraceCredential", () => {
    it("asks in a danger form, revokes, refreshes, reloads and confirms", async () => {
        const h = issuing(connectHarness(createHarness()));
        const reload = vi.fn(async () => {});
        revokeTraceCredential(h.studio, credential(), reload);
        const request = h.studio.form!;
        expect(request.danger).toBe(true);
        expect(request.description).toBe(
            "Stop order-service from submitting new traces. In-flight captures that committed first and existing stored records remain.",
        );

        await request.onSubmit({}, form);

        expect(
            posted(h, "/v1/trace-credentials/cred-0001/revoke"),
        ).toHaveLength(1);
        expect(
            h.calls.some((call) => call.path === "/v1/trace-credentials"),
        ).toBe(true);
        expect(reload).toHaveBeenCalledOnce();
        expect(h.studio.notice.message).toBe("Credential revoked.");
    });
});

describe("openers", () => {
    it("open the credential and its connection check by ID", () => {
        const h = connectHarness(createHarness());
        openTraceCredential(h.studio, credential());
        expect(h.studio.detail).toEqual({
            key: "trace-credential:cred-0001",
            title: "order-service",
            label: "Application access",
            view: "trace-credential",
            params: { id: "cred-0001" },
        });
        openTraceConnection(h.studio, credential());
        expect(h.studio.detail).toEqual({
            key: "trace-connection:cred-0001",
            title: "Check from your service",
            label: "Application connection",
            view: "trace-connection",
            params: { id: "cred-0001" },
        });
    });
});
