import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
import { openTrace } from "../open.ts";
import {
    digest,
    outcome,
    outcomesDigest,
    sent,
    trace,
} from "./testing/fixtures.ts";
import TraceView from "./trace-view.svelte";
import type { TraceDetail } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const path = "/v1/traces/trace-0001";

async function show(record: TraceDetail = trace()) {
    const h = connectHarness(createHarness());
    let current = record;
    h.route = async (url, options) => {
        if (url === path) return h.response(200, current);
        if (url === `${path}/review` && options.method === "POST") {
            const body = JSON.parse(String(options.body));
            current = {
                ...current,
                status: body.decision === "approve" ? "approved" : "rejected",
                review: {
                    expected: body.expected ?? null,
                    actor: "operator@example.com",
                    review_ref: body.review_ref,
                    outcomes_digest: body.outcomes_digest,
                },
            };
            return h.response(200, current);
        }
        if (url === "/v1/trace-outcomes" && options.method === "POST") {
            const body = JSON.parse(String(options.body));
            current = {
                ...current,
                outcomes: {
                    digest: "n".repeat(64),
                    items: [
                        ...(current.outcomes?.items ?? []),
                        outcome({
                            id: body.outcome_id,
                            supersedes: body.supersedes ?? null,
                            body: {
                                signal: body.signal,
                                value: body.value,
                                basis: body.basis,
                                observed_at: body.observed_at,
                                evidence_ref: body.evidence_ref,
                                note: body.note ?? null,
                            },
                        }),
                    ],
                },
            };
            return h.response(200, { id: body.outcome_id });
        }
        return h.normal(url);
    };
    openTrace(h.studio, { id: record.id });
    const context = studioContext(h.studio);
    render(TraceView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
    await expect
        .element(page.getByText("Capture details", { exact: true }))
        .toBeVisible();
    return h;
}

it("shows the trace and its content as text and retitles the detail", async () => {
    const base = trace();
    const h = await show(
        trace({
            body: {
                ...base.body,
                operation: "<b>check</b>",
                content: {
                    input: "<img src=x onerror=alert(1)>",
                    output: "Yes.",
                    calls: [
                        {
                            name: "lookup_order",
                            description: "Reads the order.",
                            arguments: { order: "SO-1042" },
                            result: { ready: true },
                        },
                    ],
                },
            },
            export_ids: ["export-0001"],
        }),
    );

    expect(h.studio.detail?.title).toBe("<b>check</b>");
    expect(h.studio.detail?.label).toBe("Trace review");
    await expect
        .element(
            page.getByText("<img src=x onerror=alert(1)>", { exact: true }),
        )
        .toBeVisible();
    expect(document.querySelector("img, b")).toBeNull();
    await expect
        .element(page.getByText("Project", { exact: true }))
        .not.toBeVisible();
    await page.getByText("Capture details", { exact: true }).click();
    await expect
        .element(page.getByText("shipment-review", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("120 ms", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "Recorded tool steps · 1" }))
        .toBeVisible();
    await expect
        .element(page.getByText('"order": "SO-1042"', { exact: false }))
        .toBeVisible();
    await expect
        .element(page.getByText("export-0001", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByRole("heading", {
                name: "Connect services",
            }),
        )
        .toBeVisible();
    expect(h.studio.selected).toMatchObject({
        type: "trace",
        id: "trace-0001",
    });
});

it("approving posts the reviewed answer with the content and outcome digests, then reloads", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Write reviewed answer" }).click();
    const form = page.getByRole("dialog", {
        name: "Write the reviewed answer",
    });
    await expect.element(form).toBeVisible();
    await form
        .getByRole("textbox", { name: "Correct answer" })
        .fill("Not yet.");
    await form
        .getByRole("textbox", { name: "Business-entity group" })
        .fill("order-SO-1042");
    await form
        .getByRole("combobox", { name: "Compare answers by" })
        .selectOptions("json_match");
    await form
        .getByRole("textbox", { name: "Review reference" })
        .fill("note-1");
    await form
        .getByRole("checkbox", {
            name: "I checked the answer, tool results and any later outcomes",
        })
        .click();
    await form.getByRole("button", { name: "Approve example" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, `${path}/review`)).toEqual({
        expected: "Not yet.",
        group: "order-SO-1042",
        metric: "json_match",
        review_ref: "note-1",
        digest,
        outcomes_digest: outcomesDigest,
        decision: "approve",
    });
    expect(h.calls.some((c) => c.path === "/v1/data/workspace")).toBe(true);
    await expect
        .element(page.getByRole("heading", { name: "Reviewed answer" }))
        .toBeVisible();
    await expect
        .element(page.getByText("approved", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Write reviewed answer" }))
        .not.toBeInTheDocument();
    expect(h.studio.notice.message).toBe("Reviewed answer saved.");
});

it("rejecting sends the reject decision with only the review reference", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Reject example" }).click();
    const form = page.getByRole("dialog", { name: "Reject this example" });
    await form.getByRole("textbox", { name: "Review reference" }).fill("dup");
    await form
        .getByRole("checkbox", { name: "This example should not be used" })
        .click();
    await form.getByRole("button", { name: "Reject example" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, `${path}/review`)).toEqual({
        review_ref: "dup",
        digest,
        outcomes_digest: outcomesDigest,
        decision: "reject",
    });
    await expect
        .element(page.getByText("rejected", { exact: true }))
        .toBeVisible();
    expect(h.studio.notice.message).toBe("Example rejected.");
});

it("a capture with removed secrets explains why it cannot be approved", async () => {
    await show(trace({ redactions: 2 }));

    await expect
        .element(page.getByText(/2 common-secret matches were removed/))
        .toBeVisible();
    await expect
        .element(
            page.getByText(/Approval requires a complete, sanitized capture/),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Write reviewed answer" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Reject example" }))
        .toBeVisible();
});

it("a metadata-only trace has no content to review", async () => {
    const base = trace();
    await show(
        trace({
            status: "metadata_only",
            body: { ...base.body, content: null, consent: null },
        }),
    );

    await expect
        .element(page.getByText(/Only metadata was recorded/))
        .toBeVisible();
    await expect.element(page.getByText(/Activity log/)).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Try an example" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Write reviewed answer" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByText(/Later outcomes/))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Add outcome" }))
        .not.toBeInTheDocument();
});

it("adds a later outcome with a stable id and reloads the trace", async () => {
    const h = await show();

    await expect.element(page.getByText(/No later results yet/)).toBeVisible();
    await page.getByRole("button", { name: "Add outcome" }).click();
    const form = page.getByRole("dialog", { name: "Add a later outcome" });
    await form
        .getByRole("textbox", { name: "Result being checked" })
        .fill("shipment-approved");
    await form
        .getByRole("combobox", { name: "Result" })
        .selectOptions("success");
    await form
        .getByRole("combobox", { name: "Based on" })
        .selectOptions("system_record");
    await form
        .getByRole("textbox", { name: "Observed at (UTC)" })
        .fill("2026-12-09T10:00:00Z");
    await form
        .getByRole("textbox", { name: "Evidence reference" })
        .fill("erp-event-9");
    await form.getByRole("button", { name: "Save outcome" }).click();

    await expect.element(form).not.toBeInTheDocument();
    const body = sent(h, "/v1/trace-outcomes") as Record<string, unknown>;
    expect(body).toMatchObject({
        signal: "shipment-approved",
        value: "success",
        basis: "system_record",
        observed_at: "2026-12-09T10:00:00.000Z",
        evidence_ref: "erp-event-9",
        project: "workflow-review",
        trace_id: trace().trace_id,
    });
    expect(body.outcome_id).toMatch(/^[0-9a-f-]{36}$/);
    expect(body).not.toHaveProperty("supersedes");
    await expect
        .element(page.getByRole("heading", { name: "Later outcomes · 1" }))
        .toBeVisible();
    expect(h.studio.notice.message).toBe(
        "Outcome saved. Training approval is unchanged.",
    );
});

it("corrects an outcome, keeping its name and the earlier record", async () => {
    const h = await show(
        trace({ outcomes: { items: [outcome()], digest: outcomesDigest } }),
    );

    await page.getByRole("button", { name: "Correct outcome" }).click();
    const form = page.getByRole("dialog", { name: "Correct an outcome" });
    const signal = form.getByRole("textbox", { name: "Result being checked" });
    await expect.element(signal).toHaveValue("shipment-approved");
    await expect.element(signal).toHaveAttribute("readonly");
    await expect
        .element(form.getByText(/Replaces shipment-approved \(success\)/))
        .toBeVisible();
    await form
        .getByRole("combobox", { name: "Result" })
        .selectOptions("failure");
    await form
        .getByRole("combobox", { name: "Based on" })
        .selectOptions("human_feedback");
    await form
        .getByRole("textbox", { name: "Evidence reference" })
        .fill("ticket-3");
    await form.getByRole("button", { name: "Save correction" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/trace-outcomes")).toMatchObject({
        signal: "shipment-approved",
        value: "failure",
        supersedes: "outcome-0001",
    });
    await expect
        .element(page.getByText("Replaced", { exact: true }))
        .toBeVisible();
    expect(
        page.getByRole("button", { name: "Correct outcome" }).elements(),
    ).toHaveLength(1);
    expect(h.studio.notice.message).toBe(
        "Correction saved. The earlier result remains in history.",
    );
});

it("says when new evidence arrived after approval", async () => {
    await show(
        trace({
            status: "approved",
            review: {
                expected: "Not yet.",
                actor: "ada",
                review_ref: "note-1",
                outcomes_digest: "older",
            },
            outcomes: { items: [outcome()], digest: outcomesDigest },
        }),
    );

    await expect
        .element(page.getByText(/New evidence arrived after approval/))
        .toBeVisible();
    await expect
        .element(page.getByText("ada · note-1", { exact: true }))
        .toBeVisible();
});

it("withdrawing opens where the trace is used first", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Withdraw trace" }).click();

    expect(h.studio.detail).toMatchObject({
        key: "trace-impact:trace-0001",
        view: "trace-impact",
        title: "Where this trace is used",
        label: "Source permissions",
    });
});

it("a revoked trace offers no review or withdrawal", async () => {
    const base = trace();
    await show(
        trace({ status: "revoked", body: { ...base.body, content: null } }),
    );

    await expect
        .element(page.getByText(/Content is no longer available/))
        .toBeVisible();
    await expect
        .element(page.getByText("Outcome content was removed with this trace."))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Withdraw trace" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Where this trace is used" }))
        .toBeVisible();
});

it("follows a linked request to its related work", async () => {
    const base = trace();
    const h = await show(
        trace({ body: { ...base.body, context: { trace_id: "4bf92f35" } } }),
    );

    const requestId = page.getByText("4bf92f35", { exact: true });
    await expect.element(requestId).not.toBeVisible();
    await page.getByText("Capture details", { exact: true }).click();
    await expect.element(requestId).toBeVisible();
    await page.getByRole("button", { name: "View related work" }).click();

    expect(h.studio.detail).toMatchObject({
        key: "trace-related:trace-0001",
        view: "trace-related",
    });
});

it("a comparison capture stays out of training and opens its report", async () => {
    const h = await show(
        trace({
            comparison: {
                state: "evaluation",
                split: "test",
                reason: "Captured while comparing models.",
                run_id: "run-0001",
            },
        }),
    );

    await expect
        .element(page.getByText("Kept out of training: test comparison"))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Write reviewed answer" }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "Open comparison report" }).click();
    expect(h.studio.detail?.key).toBe("environment-report:run-0001");
});

it("a late trace read after the detail closed is dropped", async () => {
    const h = connectHarness(createHarness());
    const gate = deferred<Response>();
    h.route = async (url) => (url === path ? gate.wait() : h.normal(url));
    openTrace(h.studio, { id: "trace-0001" });
    render(TraceView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });
    await expect.poll(() => gate.requested).toBe(true);
    h.studio.closeDetail();
    gate.resolve(h.response(200, trace()));
    await new Promise((resolve) => setTimeout(resolve, 50));

    expect(h.studio.selected).toBeNull();
    await expect
        .element(page.getByText("Capture details", { exact: true }))
        .not.toBeInTheDocument();
});

it("shows why the trace could not be loaded", async () => {
    const h = connectHarness(createHarness());
    h.route = async (url) =>
        url === path ? h.response(404, { detail: "Not found" }) : h.normal(url);
    openTrace(h.studio, { id: "trace-0001" });
    render(TraceView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });

    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("This trace could not be loaded.");
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Not found");
});
