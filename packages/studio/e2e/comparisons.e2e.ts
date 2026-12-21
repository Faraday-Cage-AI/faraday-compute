import type { Page, Route } from "@playwright/test";
import { callApi, openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

interface SavedEnvironment {
    id: string;
    name?: string;
    spec?: { name?: string };
}

const endpoint = {
    config: {
        name: "baseline",
        model: "local",
        base_url: "http://localhost:9",
        data_policy_ref: "synthetic",
        tool_calling: "disabled",
    },
};

const worker = {
    running: true,
    accepting: true,
    active: 0,
    queued: 0,
    max_active: 4,
    available_slots: 4,
    checked_at: "2026-12-10T01:00:00Z",
};

function plan(environmentId: string, spec: Record<string, unknown>) {
    return {
        environment_id: environmentId,
        spec: { ...spec, models: ["baseline"] },
        budgets: { approved: { reserved_usd: "0.5", available_usd: "10" } },
        blockers: [],
        issues: [],
        worker,
        unique_tasks_per_model: 1,
        cases_per_model: 1,
        measured_cases_per_model: 1,
        maximum_model_requests: 8,
        evidence_kind: "synthetic",
        approval_digest: "approved-digest",
    };
}

function report(
    runId: string,
    environmentId: string,
    state: "running" | "completed",
) {
    const done = state === "completed";
    return {
        id: runId,
        status: state,
        execution: { state },
        plan: plan(environmentId, { split: "dev", protocol: "json_actions" }),
        summary: [
            {
                model: "baseline",
                passed: done ? 1 : 0,
                coverage_gaps: 0,
                completed_cases: done ? 1 : 0,
                planned_cases: 1,
            },
        ],
        cases: [],
        responses_received: done ? 1 : 0,
        request_accounting: {
            pending: done ? 0 : 1,
            reserved_attempts: 1,
            unknown: 0,
            failed: 0,
            not_reserved: 0,
        },
        request_costs: {
            held_usd: "0.01",
            recorded_charges_usd: "0",
            awaiting_charge_review: 1,
            unrecorded_accounting: 0,
        },
        request_evidence: [
            {
                id: "attempt-1",
                endpoint: "baseline",
                task_id: "task-1",
                step: 1,
                status: done ? "completed" : "pending",
                ledger_recorded: true,
                review_budget: "approved",
                budget: { held_usd: "0.01", recorded_charge_usd: null },
            },
        ],
        evidence_checked_at: "2026-12-10T01:00:00Z",
        meaning: "Recorded-path benchmark on synthetic tasks.",
    };
}

/**
 * Answers the endpoint list, the preview, the submission and the report from the browser,
 * so no model is called. Returns the submissions the page made.
 */
async function mockComparison(
    page: Page,
    environmentId: string,
    reply: "accepted" | "lost" | "existing" = "accepted",
) {
    const submissions: { headers: Record<string, string>; body: unknown }[] =
        [];
    let runId = "";
    let reads = 0;
    await page.route(
        (url) => url.pathname === "/v1/inference/endpoints",
        (route: Route) => route.fulfill({ json: [endpoint] }),
    );
    await page.route(
        (url) => url.pathname.endsWith("/benchmark-plan"),
        (route: Route) =>
            route.fulfill({
                json: plan(environmentId, route.request().postDataJSON()),
            }),
    );
    await page.route(
        (url) => url.pathname === `/v1/environments/${environmentId}/runs`,
        (route: Route) => {
            if (route.request().method() !== "POST") return route.fallback();
            const headers = route.request().headers();
            runId = headers["idempotency-key"] ?? "";
            submissions.push({ headers, body: route.request().postDataJSON() });
            if (reply === "lost") return route.abort("connectionreset");
            if (reply === "existing") {
                return route.fulfill({
                    status: 409,
                    json: {
                        detail: "A comparison with this ID already exists.",
                        comparison_admission: {
                            run_id: runId,
                            state: "existing",
                        },
                    },
                });
            }
            return route.fulfill({ status: 201, json: { id: runId } });
        },
    );
    await page.route(
        (url) => url.pathname.startsWith("/v1/environments/reports/"),
        (route: Route) => {
            reads++;
            return route.fulfill({
                json: report(
                    runId,
                    environmentId,
                    reads < 3 ? "running" : "completed",
                ),
            });
        },
    );
    return submissions;
}

async function reviewBaseline(page: Page, name: string) {
    await openConnected(page, "/environments");
    await page.getByRole("button", { name, exact: true }).first().click();
    await page
        .getByRole("dialog")
        .getByRole("button", { name: "New comparison" })
        .click();
    const form = page.getByRole("dialog", { name: "Benchmark models" });
    await form.getByRole("checkbox", { name: /baseline · local/ }).check();
    await form.getByRole("button", { name: "Review budget" }).click();
    return page.getByRole("dialog", { name: "Review comparison" });
}

for (const reply of ["lost", "existing"] as const) {
    test(
        "recover the original comparison without resubmitting when the reply is " +
            reply,
        async ({ page, request }) => {
            const saved = await callApi<SavedEnvironment>(
                request,
                "/v1/environments/example",
                {},
            );
            const submissions = await mockComparison(page, saved.id, reply);
            const review = await reviewBaseline(
                page,
                saved.spec?.name ?? saved.name ?? "",
            );
            await review
                .getByRole("checkbox", { name: /I approve these destinations/ })
                .check();
            const run = review.getByRole("button", { name: "Run comparison" });
            await run.click();
            const status =
                reply === "lost" ? "Status unconfirmed" : "Comparison saved";
            await expect(
                review.getByText(status, { exact: true }),
            ).toBeVisible();
            await expect(review.getByText("Submitting comparison")).toHaveCount(
                0,
            );
            await expect(run).toBeDisabled();
            await expect(review.getByText("$10.00 available")).toHaveCount(0);
            const recover = review.getByRole("button", {
                name: "Check saved report",
            });
            await expect(recover).toBeInViewport();
            await expect(
                review.getByText(
                    reply === "lost"
                        ? /Submission outcome is unknown/
                        : /This run was saved/,
                ),
            ).toBeInViewport();
            expect(submissions).toHaveLength(1);
            const id = submissions[0].headers["idempotency-key"];
            expect(id).toMatch(/^[0-9a-f-]{36}$/);
            await review.getByText("Run ID and details").click();
            await expect(review.getByText(id, { exact: true })).toBeVisible();
            const read = page.waitForRequest(
                (req) =>
                    req.method() === "GET" &&
                    new URL(req.url()).pathname ===
                        "/v1/environments/reports/" + id,
            );
            await recover.click();
            await read;
            const result = page.getByRole("dialog", {
                name: "Workflow comparison",
            });
            await expect(
                result.getByRole("group", { name: "Comparison actions" }),
            ).toBeVisible();
            expect(submissions).toHaveLength(1);
        },
    );
}

test("a lower project limit makes a rejected comparison visible and requires a new approval", async ({
    page,
    request,
}) => {
    const saved = await callApi<SavedEnvironment>(
        request,
        "/v1/environments/example",
        {},
    );
    const name = saved.spec?.name ?? saved.name ?? "";
    await mockComparison(page, saved.id);
    let attempts = 0;
    await page.route("**/v1/environments/" + saved.id + "/runs", (route) => {
        if (route.request().method() !== "POST") return route.fallback();
        attempts++;
        const detail = "The monthly budget cannot cover these requests.";
        return route.fulfill({
            status: 409,
            json: {
                detail,
                comparison_admission: {
                    run_id: route.request().headers()["idempotency-key"],
                    state: "rejected",
                    issues: [
                        {
                            code: "monthly_budget",
                            message: detail,
                            budget: "project",
                            required_usd: "0.500000",
                            available_usd: "0.100000",
                        },
                    ],
                },
            },
        });
    });
    const review = await reviewBaseline(page, name);
    const consent = review.getByRole("checkbox", {
        name: /I approve these destinations/,
    });
    const run = review.getByRole("button", { name: "Run comparison" });
    await expect(review.getByText("$10.00 available")).toBeVisible();
    await consent.check();
    await run.click();
    await expect(
        review.getByText("$0.50 needed · $0.10 available"),
    ).toBeInViewport();
    await expect(review.getByText(/Monthly project limit/)).toBeInViewport();
    await expect(review.getByText("$10.00 available")).toHaveCount(0);
    await expect(run).toBeDisabled();
    await review.getByRole("button", { name: "Refresh preview" }).click();
    await expect(review.getByText("$10.00 available")).toBeVisible();
    await expect(consent).not.toBeChecked();
    await expect(run).toBeDisabled();
    expect(attempts).toBe(1);
});

test("a comparison is previewed, approved once and followed to its request evidence", async ({
    page,
    request,
}) => {
    const saved = await callApi<SavedEnvironment>(
        request,
        "/v1/environments/example",
        {},
    );
    const name = saved.spec?.name ?? saved.name ?? "";
    const submissions = await mockComparison(page, saved.id);

    const review = await reviewBaseline(page, name);
    await expect(review.getByText("No model calls made")).toBeVisible();
    await expect(
        review.getByRole("heading", { name: "Data goes to" }),
    ).toBeVisible();
    await expect(review.getByText("baseline · local")).toBeVisible();
    await review
        .getByRole("checkbox", { name: /I approve these destinations/ })
        .check();
    await review.getByRole("button", { name: "Run comparison" }).click();

    const comparison = page.getByRole("dialog", {
        name: "Workflow comparison",
    });
    await expect(
        comparison.getByRole("group", { name: "Comparison actions" }),
    ).toBeVisible();
    expect(submissions).toHaveLength(1);
    expect(submissions[0].body).toMatchObject({
        approved: true,
        approved_plan: "approved-digest",
    });
    expect(submissions[0].headers["idempotency-key"]).toMatch(
        /^[0-9a-f-]{36}$/,
    );

    await expect(
        comparison.getByRole("button", { name: "Review a new comparison" }),
    ).toBeVisible({ timeout: 10_000 });
    await expect(
        comparison.getByText(/Latest 1 of 1 recorded\s+attempts/),
    ).toBeVisible();
    await comparison.getByRole("button", { name: "Inspect request" }).click();

    const evidence = page.getByRole("dialog", { name: "Request evidence" });
    await expect(
        evidence.getByText("attempt-1", { exact: true }),
    ).toBeVisible();
    await expect(
        evidence.getByText(
            "The hold remains until an operator records a charge. Review this request's charge in Inference.",
        ),
    ).toBeVisible();
    await evidence.getByRole("button", { name: "Back to comparison" }).click();
    await expect(
        page.getByRole("dialog", { name: "Workflow comparison" }),
    ).toBeVisible();
    expect(submissions).toHaveLength(1);
});
