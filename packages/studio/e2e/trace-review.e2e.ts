import { readFile } from "node:fs/promises";
import type { Page, Route } from "@playwright/test";
import type { TraceImpact } from "#lib/features/traces/detail/types.ts";
import { notice, openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

const digest = "d".repeat(64);
const id = "review-e2e";
const path = `/v1/traces/${id}`;

type Outcome = {
    id: string;
    actor: string;
    created_at: string;
    supersedes: string | null;
    redactions: number;
    body: Record<string, unknown>;
};

/** A pending trace with content, outcome permission and request context. */
function pending() {
    return {
        id,
        project: "synthetic",
        status: "pending",
        trace_id: "7f0c1d2e-0000-4000-8000-000000000001",
        digest,
        created_at: "2026-12-09T10:00:00Z",
        expires_at: "2027-01-09T10:00:00Z",
        redactions: 0,
        comparison: null,
        review: null as Record<string, unknown> | null,
        outcomes: { items: [] as Outcome[], digest: "o".repeat(64) },
        export_ids: [],
        events: [{ action: "recorded", at: "2026-12-09T10:00:00Z" }],
        body: {
            workflow: "order-review",
            operation: "orders.review",
            source_kind: "sdk",
            source_ref: "req-42",
            evidence_kind: "synthetic",
            outcome: "completed",
            duration_ms: 120,
            context: {
                trace_id: "4bf92f3577b34da6a3ce929d0e0e4736",
                span_id: "00f067aa0ba902b7",
            },
            consent: {
                fields: ["input", "output", "outcomes"],
                retention_days: 30,
                redaction_ref: "redaction-1",
                policy: {
                    tenant: "synthetic",
                    project: "synthetic",
                    principals: ["operator@example.com"],
                    approved_by: "operator@example.com",
                    rights_ref: "agreement-7",
                    allowed_uses: ["training", "evaluation"],
                },
            },
            content: {
                input: "Is order SO-1042 ready to ship?",
                output: "Yes.",
                calls: [],
            },
        },
    };
}

const step = (
    span: string,
    parent: string | null,
    operation: string,
    traceId = span,
) => ({
    id: traceId,
    span_id: span,
    parent_span_id: parent,
    workflow: "order-review",
    operation,
    source_ref: "req-42",
    source_kind: "sdk",
    outcome: "completed",
    status: "pending",
    duration_ms: 12,
});

/**
 * Serves the trace, its review, outcomes, related steps and impact from memory, so the
 * review changes what the next read returns.
 */
async function mockTrace(page: Page) {
    const trace = pending();
    const sent: Record<string, unknown[]> = { review: [], outcomes: [] };
    const listed = () => ({
        id: trace.id,
        project: trace.project,
        status: trace.status,
        trace_id: trace.trace_id,
        created_at: trace.created_at,
        expires_at: trace.expires_at,
        body: {
            workflow: trace.body.workflow,
            operation: trace.body.operation,
            source_kind: trace.body.source_kind,
            evidence_kind: trace.body.evidence_kind,
        },
    });
    await page.route(
        (url) => url.pathname === "/v1/traces",
        (route: Route) =>
            route.fulfill({
                json: { items: [listed()], errors: [], next_cursor: null },
            }),
    );
    await page.route(
        (url) => url.pathname === path,
        (route: Route) => route.fulfill({ json: trace }),
    );
    await page.route(
        (url) => url.pathname === `${path}/review`,
        (route: Route) => {
            const body = route.request().postDataJSON();
            sent.review.push(body);
            trace.status =
                body.decision === "approve" ? "approved" : "rejected";
            trace.review = {
                expected: body.expected ?? null,
                actor: "operator@example.com",
                review_ref: body.review_ref ?? null,
                outcomes_digest: body.outcomes_digest,
            };
            return route.fulfill({ json: trace });
        },
    );
    await page.route(
        (url) => url.pathname === "/v1/trace-outcomes",
        (route: Route) => {
            const body = route.request().postDataJSON();
            sent.outcomes.push(body);
            trace.outcomes = {
                digest: "n".repeat(64),
                items: [
                    ...trace.outcomes.items,
                    {
                        id: body.outcome_id,
                        actor: "operator@example.com",
                        created_at: "2026-12-10T10:00:00Z",
                        supersedes: body.supersedes ?? null,
                        redactions: 0,
                        body: {
                            signal: body.signal,
                            value: body.value,
                            basis: body.basis,
                            observed_at: body.observed_at,
                            evidence_ref: body.evidence_ref,
                            note: body.note ?? null,
                        },
                    },
                ],
            };
            return route.fulfill({ json: { id: body.outcome_id } });
        },
    );
    await page.route(
        (url) => url.pathname === `${path}/related`,
        (route: Route) =>
            route.fulfill({
                json: {
                    anchor_id: id,
                    project: "synthetic",
                    evidence_kind: "synthetic",
                    context: trace.body.context,
                    total: 2,
                    limit: 100,
                    truncated: false,
                    items: [
                        step(
                            "aaaaaaaaaaaaaaaa",
                            null,
                            "orders.receive",
                            "root-e2e",
                        ),
                        step(
                            "00f067aa0ba902b7",
                            "aaaaaaaaaaaaaaaa",
                            "orders.review",
                            id,
                        ),
                    ],
                    missing_parents: [],
                    cycle_spans: [],
                    errors: [],
                },
            }),
    );
    await page.route(
        (url) => url.pathname === `${path}/impact`,
        (route: Route) =>
            route.fulfill({
                json: {
                    trace_id: trace.id,
                    trace_status: trace.status,
                    expires_at: trace.expires_at,
                    decisions: [
                        {
                            at: "2026-12-10T09:00:00Z",
                            actor: "operator@example.com",
                            action: "approve",
                        },
                    ],
                    managed_runs: [],
                    download_authorizations: [],
                    exports: [],
                    source_usable: true,
                    environments: [
                        {
                            id: "env-e2e",
                            name: "order-env",
                            source_eligibility: {
                                state: "eligible",
                                usable: true,
                                reason: "",
                            },
                        },
                    ],
                    learning_drafts: [],
                    job_plans: [],
                    export_ids: [],
                    truncated: false,
                    errors: [],
                    boundary:
                        "Withdrawal does not delete copies outside this workspace.",
                    checked_at: "2026-12-10T10:00:00Z",
                } satisfies TraceImpact,
            }),
    );
    return sent;
}

test("reviews a trace, adds a later outcome, follows its request and checks where it is used", async ({
    page,
}) => {
    const sent = await mockTrace(page);
    await openConnected(page, "/traces");
    await page
        .getByRole("button", { name: "orders.review", exact: true })
        .first()
        .click();

    let detail = page.getByRole("dialog", { name: "orders.review" });
    await expect(detail).toBeVisible();
    await expect(
        detail.getByText("Is order SO-1042 ready to ship?", { exact: true }),
    ).toBeVisible();
    await expect(detail.getByText("120 ms", { exact: true })).toBeHidden();
    await detail.getByText("Capture details", { exact: true }).click();
    await expect(detail.getByText("120 ms", { exact: true })).toBeVisible();

    await detail.getByRole("button", { name: "Write reviewed answer" }).click();
    const review = page.getByRole("dialog", {
        name: "Write the reviewed answer",
    });
    await expect(review).toBeVisible();
    await review
        .getByRole("textbox", { name: "Correct answer" })
        .fill("Not yet.");
    await review
        .getByRole("textbox", { name: "Business-entity group" })
        .fill("order-SO-1042");
    await review
        .getByRole("textbox", { name: "Review reference" })
        .fill("note-1");
    await review
        .getByRole("checkbox", {
            name: "I checked the answer, tool results and any later outcomes",
        })
        .click();
    await review.getByRole("button", { name: "Approve example" }).click();
    await expect(review).toBeHidden();
    await expect(notice(page, "Reviewed answer saved.")).toBeVisible();
    expect(sent.review).toEqual([
        expect.objectContaining({
            expected: "Not yet.",
            group: "order-SO-1042",
            review_ref: "note-1",
            digest,
            outcomes_digest: "o".repeat(64),
            decision: "approve",
        }),
    ]);
    await expect(
        detail.getByRole("heading", { name: "Reviewed answer" }),
    ).toBeVisible();
    await expect(
        detail.getByRole("button", { name: "Write reviewed answer" }),
    ).toBeHidden();

    await detail.getByRole("button", { name: "Add outcome" }).click();
    const outcome = page.getByRole("dialog", { name: "Add a later outcome" });
    await outcome
        .getByRole("textbox", { name: "Result being checked" })
        .fill("shipment-approved");
    await outcome
        .getByRole("combobox", { name: "Result" })
        .selectOption("success");
    await outcome
        .getByRole("combobox", { name: "Based on" })
        .selectOption("system_record");
    await outcome
        .getByRole("textbox", { name: "Observed at (UTC)" })
        .fill("2026-12-09T10:00:00Z");
    await outcome
        .getByRole("textbox", { name: "Evidence reference" })
        .fill("erp-event-9");
    await outcome.getByRole("button", { name: "Save outcome" }).click();
    await expect(outcome).toBeHidden();
    await expect(
        notice(page, "Outcome saved. Training approval is unchanged."),
    ).toBeVisible();
    expect(sent.outcomes).toEqual([
        expect.objectContaining({
            signal: "shipment-approved",
            value: "success",
            basis: "system_record",
            observed_at: "2026-12-09T10:00:00.000Z",
            evidence_ref: "erp-event-9",
            project: "synthetic",
            trace_id: "7f0c1d2e-0000-4000-8000-000000000001",
        }),
    ]);
    await expect(
        detail.getByRole("heading", { name: "Later outcomes · 1" }),
    ).toBeVisible();
    await expect(
        detail.getByText(/New evidence arrived after approval/),
    ).toBeVisible();

    await detail.getByRole("button", { name: "View related work" }).click();
    detail = page.getByRole("dialog", { name: "Related work" });
    const steps = detail.getByRole("list", { name: "Related request steps" });
    await expect(steps).toBeVisible();
    await expect(
        detail.getByRole("heading", { name: "2 recorded steps" }),
    ).toBeVisible();
    await expect(steps.getByRole("listitem")).toHaveCount(2);
    await expect(steps.getByRole("listitem").nth(1)).toContainText("Selected");
    await detail.getByRole("button", { name: "Back to capture" }).click();

    detail = page.getByRole("dialog", { name: "orders.review" });
    await detail.getByRole("button", { name: "Withdraw trace" }).click();
    detail = page.getByRole("dialog", { name: "Where this trace is used" });
    await expect(
        detail.getByRole("heading", { name: "Workflow environments" }),
    ).toBeVisible();
    await expect(detail.getByText("order-env", { exact: true })).toBeVisible();
    await expect(
        detail.getByText(
            "Withdrawal does not delete copies outside this workspace.",
        ),
    ).toBeVisible();
    await expect(
        detail.getByRole("button", { name: "Withdraw trace" }),
    ).toBeVisible();
    const ready = page.waitForEvent("download");
    await detail.getByRole("button", { name: "Download report" }).click();
    const file = await ready;
    expect(file.suggestedFilename()).toBe(`trace-use-${id}.json`);
    const report = JSON.parse(await readFile(await file.path(), "utf8"));
    expect(report).toMatchObject({
        trace_id: id,
        trace_status: "approved",
        environments: [{ id: "env-e2e" }],
        decisions: [{ action: "approve", actor: "operator@example.com" }],
    });
    await detail.getByRole("button", { name: "Back to trace" }).click();
    await expect(
        page.getByRole("dialog", { name: "orders.review" }),
    ).toBeVisible();
});
