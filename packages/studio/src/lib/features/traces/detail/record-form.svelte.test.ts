import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { openRecordTrace } from "../open.ts";
import { sent } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

function open() {
    const h = connectHarness(createHarness());
    h.route = async (url, options) =>
        url === "/v1/traces" && options.method === "POST"
            ? h.response(200, { id: "trace-new" })
            : h.normal(url);
    render(FormHost, { context: studioContext(h.studio) });
    expect(openRecordTrace(h.studio)).toBe(true);
    const form = page.getByRole("dialog", { name: "Record a trace" });
    return { h, form };
}

it("records metadata only by default and opens the recorded trace", async () => {
    const { h, form } = open();

    await expect
        .element(form.getByRole("textbox", { name: "Request" }))
        .not.toBeInTheDocument();
    await expect
        .element(form.getByRole("textbox", { name: "Permission reference" }))
        .not.toBeInTheDocument();
    await form
        .getByRole("textbox", { name: "Source reference" })
        .fill("req-42");
    await form.getByRole("button", { name: "Record trace" }).click();

    await expect.element(form).not.toBeInTheDocument();
    const body = sent(h, "/v1/traces") as Record<string, unknown>;
    expect(body).toEqual({
        trace_id: body.trace_id,
        workflow: "shipment-review",
        project: "workflow-review",
        source_kind: "application",
        source_ref: "req-42",
        evidence_kind: "synthetic",
    });
    expect(body.trace_id).toMatch(/^[0-9a-f-]{36}$/);
    expect(h.studio.detail).toMatchObject({
        key: "trace:trace-new",
        view: "trace",
    });
    expect(h.studio.notice.message).toBe(
        "Trace recorded. It has not been approved for training.",
    );
});

it("shows the content and permission fields once content capture is allowed", async () => {
    const { h, form } = open();

    await form
        .getByRole("checkbox", {
            name: "I have permission to store the content fields below",
        })
        .click();
    await form.getByRole("textbox", { name: "Source reference" }).fill("req-7");
    await form.getByRole("textbox", { name: "Request" }).fill("Ready?");
    await form.getByRole("textbox", { name: "Recorded answer" }).fill("Yes.");
    await form
        .getByRole("textbox", { name: "Permission reference" })
        .fill("agreement-7");
    await form
        .getByRole("textbox", { name: "Permission approved by" })
        .fill("ada@example.com");
    await form
        .getByRole("textbox", { name: "Content redaction check" })
        .fill("redaction-1");
    await form
        .getByRole("checkbox", {
            name: "Permission also covers training and evaluation after human review",
        })
        .click();
    await form.getByRole("button", { name: "Record trace" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/traces")).toMatchObject({
        source_ref: "req-7",
        content: { input: "Ready?", output: "Yes." },
        consent: {
            fields: ["input", "output"],
            retention_days: 7,
            redaction_ref: "redaction-1",
            policy: {
                tenant: "synthetic",
                approved_by: "ada@example.com",
                rights_ref: "agreement-7",
                allowed_uses: ["training", "evaluation"],
            },
        },
    });
});

it("content capture without content or later outcomes keeps the form open", async () => {
    const { h, form } = open();

    await form
        .getByRole("checkbox", {
            name: "I have permission to store the content fields below",
        })
        .click();
    await form.getByRole("textbox", { name: "Source reference" }).fill("req-7");
    await form.getByRole("textbox", { name: "Permission reference" }).fill("r");
    await form
        .getByRole("textbox", { name: "Permission approved by" })
        .fill("ada");
    await form
        .getByRole("textbox", { name: "Content redaction check" })
        .fill("x");
    await form.getByRole("button", { name: "Record trace" }).click();

    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent(/Select content or later outcomes/);
    expect(h.calls.some((c) => c.path === "/v1/traces")).toBe(false);
});
