import { randomBytes, randomUUID } from "node:crypto";
import type { APIRequestContext, Page } from "@playwright/test";
import { callApi, notice, openConnected, token } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

/**
 * Ingest through the Python operator, then review, export and withdraw in Studio with the
 * trace routes answered by the Go operator on the same database. Python reads back what Go
 * wrote, so a record either operator cannot verify fails the test.
 */
const goUrl = process.env.FARADAY_E2E_GO_URL;
test.skip(
    !goUrl,
    "Set FARADAY_E2E_GO_URL to a Go operator that shares the Python operator's database",
);

const traceRoutes = /^\/v1\/(traces|trace-outcomes)(\/|$)/;

/** Sends only the trace routes to the Go operator; the rest of Studio keeps using Python. */
async function useGoForTraces(page: Page, go: APIRequestContext) {
    const served: string[] = [];
    await page.route(
        (url) => traceRoutes.test(url.pathname),
        async (route) => {
            const request = route.request();
            const url = new URL(request.url());
            served.push(`${request.method()} ${url.pathname}`);
            const headers: Record<string, string> = {};
            for (const name of ["authorization", "content-type", "accept"]) {
                const value = request.headers()[name];
                if (value) headers[name] = value;
            }
            const response = await go.fetch(
                `${goUrl}${url.pathname}${url.search}`,
                {
                    method: request.method(),
                    headers,
                    data: request.postDataBuffer() ?? undefined,
                    failOnStatusCode: false,
                },
            );
            await route.fulfill({ response });
        },
    );
    return served;
}

test("a trace ingested by Python is reviewed, exported and withdrawn through Go", async ({
    page,
    request,
}) => {
    const suffix = randomBytes(4).toString("hex");
    const operation = `orders.review-${suffix}`;
    const workflow = `order-review-${suffix}`;
    const input = `Can order ${suffix} ship today?`;
    const ingested = await callApi<{ id: string; digest: string }>(
        request,
        "/v1/traces",
        {
            trace_id: randomUUID(),
            project: "synthetic",
            workflow,
            evidence_kind: "synthetic",
            source_kind: "erp",
            source_ref: `synthetic:${suffix}`,
            operation,
            consent: {
                fields: ["input", "output", "calls", "outcomes"],
                retention_days: 7,
                redaction_ref: "Synthetic data",
                policy: {
                    tenant: "studio-e2e",
                    project: "synthetic",
                    principals: ["operator"],
                    approved_by: "operator",
                    rights_ref: "Synthetic end-to-end test",
                    allowed_uses: ["training", "evaluation"],
                },
            },
            content: { input, output: "Yes" },
        },
    );
    const id = ingested.id;
    const read = () =>
        callApi<{
            status: string;
            review: { expected: string } | null;
            export_ids: string[];
            body: { content: unknown };
        }>(request, `/v1/traces/${id}`);
    expect((await read()).status).toBe("pending");

    const served = await useGoForTraces(page, request);
    await openConnected(page, "/traces");
    await page.getByRole("button", { name: operation, exact: true }).click();
    const detail = page.getByRole("dialog", { name: operation });
    await expect(detail).toBeVisible();
    await expect(detail.getByText(input, { exact: true })).toBeVisible();

    // Review.
    await detail.getByRole("button", { name: "Write reviewed answer" }).click();
    const review = page.getByRole("dialog", {
        name: "Write the reviewed answer",
    });
    await review
        .getByRole("textbox", { name: "Correct answer" })
        .fill("No, the order is on hold.");
    await review
        .getByRole("textbox", { name: "Business-entity group" })
        .fill(`order-${suffix}`);
    await review
        .getByRole("textbox", { name: "Review reference" })
        .fill("checked-in-e2e");
    await review
        .getByRole("checkbox", {
            name: "I checked the answer, tool results and any later outcomes",
        })
        .click();
    await review.getByRole("button", { name: "Approve example" }).click();
    await expect(notice(page, "Reviewed answer saved.")).toBeVisible();
    await expect(
        detail.getByRole("heading", { name: "Reviewed answer" }),
    ).toBeVisible();
    const approved = await read();
    expect(approved.status).toBe("approved");
    expect(approved.review?.expected).toBe("No, the order is on hold.");

    // Export the reviewed example. Python re-verifies the receipt Go stored.
    await detail.getByRole("button", { name: "Close" }).first().click();
    await page.getByRole("button", { name: "Export examples" }).click();
    const form = page.getByRole("dialog", { name: "Export reviewed examples" });
    await form
        .getByRole("checkbox", { name: new RegExp(`${workflow} · synthetic`) })
        .check();
    await form
        .getByRole("checkbox", {
            name: "I will manage retention for this downloaded copy",
        })
        .check();
    const download = page.waitForEvent("download");
    await form.getByRole("button", { name: "Download examples" }).click();
    const file = await download;
    expect(file.suggestedFilename()).toMatch(/^traces-[0-9a-f-]{36}\.zip$/);
    const [exportId] = (await read()).export_ids;
    expect(file.suggestedFilename()).toBe(`traces-${exportId}.zip`);
    const archive = await request.fetch(`/v1/traces/exports/${exportId}`, {
        headers: { Authorization: `Bearer ${token}` },
    });
    expect(archive.status()).toBe(200);
    expect(archive.headers()["content-type"]).toBe("application/zip");
    expect((await archive.body()).subarray(0, 2).toString()).toBe("PK");

    // Withdraw. The inventory comes from Go; the content removal is checked in Python.
    await openConnected(page, "/traces");
    await page.getByRole("button", { name: operation, exact: true }).click();
    await page
        .getByRole("dialog", { name: operation })
        .getByRole("button", { name: "Withdraw trace" })
        .click();
    const impact = page.getByRole("dialog", {
        name: "Where this trace is used",
    });
    await expect(impact).toBeVisible();
    await impact.getByRole("button", { name: "Withdraw trace" }).click();
    const withdraw = page.getByRole("alertdialog", {
        name: "Withdraw captured content",
    });
    await withdraw
        .getByRole("combobox", { name: "Reason" })
        .selectOption("consent_withdrawn");
    await withdraw
        .getByRole("checkbox", {
            name: "Remove the stored content and block new linked use",
        })
        .click();
    await withdraw.getByRole("button", { name: "Withdraw content" }).click();
    await expect(withdraw).toBeHidden();

    const withdrawn = await read();
    expect(withdrawn.status).toBe("revoked");
    expect(withdrawn.body.content).toBeNull();
    expect(withdrawn.review).toBeNull();
    // Withdrawal blocks any later download of the export built from it.
    const blocked = await request.fetch(`/v1/traces/exports/${exportId}`, {
        headers: { Authorization: `Bearer ${token}` },
    });
    expect(blocked.status()).toBe(409);

    // The test only means something if Go answered each step.
    for (const call of [
        `GET /v1/traces/${id}`,
        `POST /v1/traces/${id}/review`,
        "POST /v1/traces/exports",
        `GET /v1/traces/${id}/impact`,
        `POST /v1/traces/${id}/revoke`,
    ]) {
        expect(served, call).toContain(call);
    }
});
