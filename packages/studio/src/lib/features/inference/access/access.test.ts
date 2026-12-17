import { execFileSync } from "node:child_process";
import { describe, expect, it } from "vitest";
import { applicationCode, grantFields, grantPreview } from "./access.ts";
import { endpoint, grant } from "./testing/fixtures.ts";

const origin = "https://studio.example";

it("keeps access serial until an operator increases the limit", () => {
    const cap = grantFields([endpoint()]).find(
        (f) => f.name === "max_concurrency",
    );
    expect(cap).toMatchObject({ min: 1, max: 32, value: 1 });
});

describe("grantPreview", () => {
    const values = {
        name: "orders-service",
        project: "factory",
        models: ["orders"],
        max_usd: "0.025000",
        approval_ref: "Approved fixture",
        max_requests: 2,
        requests_per_minute: 1,
        max_concurrency: 1,
        max_input_chars: 128,
        max_output_tokens: 8,
        expires_in_hours: 1,
    };

    it("pins each chosen model to its endpoint and budget digests", () => {
        const preview = grantPreview([endpoint()], values, "request-uuid");
        expect(preview.body).toEqual({
            ...values,
            request_id: "request-uuid",
            models: [
                {
                    endpoint: "orders",
                    digest: "a".repeat(64),
                    budget_digest: "b".repeat(64),
                },
            ],
        });
        expect(preview.member).toBe(false);
    });

    it("refuses no models and models of another project", () => {
        expect(() =>
            grantPreview([endpoint()], { ...values, models: [] }, "id"),
        ).toThrow(/Choose between/);
        expect(() =>
            grantPreview([endpoint()], { ...values, project: "other" }, "id"),
        ).toThrow(/belongs to this project/);
    });

    it("asks for a teammate's company email only when granting a teammate", () => {
        const names = (member: boolean) =>
            grantFields([endpoint()], { member }).map((field) => field.name);
        expect(names(false)).not.toContain("member_email");
        expect(
            grantFields([endpoint()], { member: true }).find(
                (field) => field.name === "member_email",
            ),
        ).toMatchObject({ required: true, label: "Company sign-in email" });
    });

    it("prefills a replacement with the previous grant's choices and limits", () => {
        const fields = grantFields([endpoint()], {
            previous: grant({ max_requests: 7 }),
        });
        const value = (name: string) =>
            fields.find((field) => field.name === name)?.value;
        expect(value("name")).toBe("orders-service");
        expect(value("models")).toEqual(["orders"]);
        expect(value("max_usd")).toBe("1.00");
        expect(value("max_requests")).toBe(7);
    });
});

it("test_generated_setup_uses_scoped_credentials_explicit_requests_and_no_implicit_proxy", () => {
    const record = grant();
    const code = applicationCode([endpoint()], record, false, origin);
    expect(code.check).toContain("/v1/inference/credentials/self");
    expect(code.check).not.toContain("/chat/completions");
    expect(JSON.parse(code.body)).toEqual({
        model: "orders",
        messages: [
            { role: "user", content: "Replace with your approved request." },
        ],
        max_tokens: 8,
    });
    for (const name of ["check", "call", "status"] as const) {
        expect(code[name]).toMatch(/FARADAY_INFERENCE_TOKEN/);
        expect(code[name]).toMatch(/--retry 0/);
        expect(code[name]).toMatch(/--noproxy '\*'/);
        expect(code[name]).not.toContain("FARADAY_API_TOKEN");
        expect(code[name]).not.toContain("--location");
        expect(code[name]).not.toContain("--insecure");
        execFileSync("/bin/sh", ["-n"], { input: code[name] });
    }
    expect(code.call).toMatch(/Idempotency-Key/);
    expect(code.status).toMatch(/REQUEST_ID/);
    expect(code.call).toContain("X-Faraday-Queue-Seconds: 15");
    expect(code.call).toContain("X-Faraday-Batch-Window-Ms: auto");
    expect(code.call).toContain("--max-time 145");
    expect(code.python).toContain('"X-Faraday-Queue-Seconds": "15"');
    expect(code.python).toContain("timeout=145.0");
    expect(code.check).not.toContain("X-Faraday-Queue");
    expect(code.status).not.toContain("X-Faraday-Queue");
    expect(code.call).not.toContain("CF_ACCESS_CLIENT_SECRET");

    const limited = endpoint();
    limited.config.limits = { ...limited.config.limits!, max_output_tokens: 3 };
    expect(
        JSON.parse(applicationCode([limited], record, false, origin).body)
            .max_tokens,
    ).toBe(3);

    expect(
        applicationCode([endpoint()], record, false, "http://127.0.0.1:8080")
            .check,
    ).toBeTruthy();
    expect(() =>
        applicationCode([endpoint()], record, true, "http://127.0.0.1:8080"),
    ).toThrow(/require HTTPS/);
    expect(() =>
        applicationCode([endpoint()], record, false, "http://remote.example"),
    ).toThrow(/HTTPS instance/);
});
