import type { Page, Route } from "@playwright/test";
import { notice, openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

const record = (id: string, status: string, extra = {}) => ({
    id,
    project: "synthetic",
    status,
    trace_id: `${id}-trace-0000`,
    created_at: "2026-12-09T10:00:00Z",
    expires_at: "2027-01-09T10:00:00Z",
    body: {
        workflow: "order-review",
        operation: `orders.${id}`,
        source_kind: "sdk",
        evidence_kind: "synthetic",
        ...extra,
    },
});

const approved = record("approved", "approved", {
    consent: { policy: { allowed_uses: ["training", "evaluation"] } },
});

/** Answers the inbox reads with fixed pages; `/v1/traces?after=100` returns `older`. */
async function mockInbox(page: Page, latest: unknown[], older: unknown[] = []) {
    await page.route(
        (url) => url.pathname === "/v1/traces",
        (route: Route) => {
            const after = new URL(route.request().url()).searchParams.get(
                "after",
            );
            return route.fulfill({
                json:
                    after === "100"
                        ? { items: older, errors: [], next_cursor: null }
                        : {
                              items: latest,
                              errors: [],
                              next_cursor: older.length ? 100 : null,
                          },
            });
        },
    );
}

test("the trace inbox shows its live status, pauses updates and loads older traces", async ({
    page,
}) => {
    await mockInbox(
        page,
        [record("latest", "pending")],
        [record("older", "metadata_only")],
    );
    await openConnected(page, "/traces");
    await expect(
        page.getByRole("heading", { level: 1, name: "Trace inbox" }),
    ).toBeVisible();
    await expect(
        page.getByRole("heading", { name: "Recorded work" }),
    ).toBeVisible();
    await expect(page.getByText("Live updates", { exact: true })).toBeVisible();
    await expect(
        page.getByRole("button", { name: "orders.latest", exact: true }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Pause updates" }).click();
    await expect(
        page.getByText("Updates paused", { exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Resume updates" }).click();
    await expect(page.getByText("Live updates", { exact: true })).toBeVisible();

    await page.getByRole("button", { name: "Load more traces" }).click();
    await expect(
        page.getByRole("button", { name: "orders.older", exact: true }),
    ).toBeVisible();
    await expect(
        page.getByText("Browsing older traces", { exact: true }),
    ).toBeVisible();
    await page.getByRole("button", { name: "Back to latest" }).click();
    await expect(
        page.getByRole("button", { name: "orders.older", exact: true }),
    ).toBeHidden();
    await expect(page.getByText("Live updates", { exact: true })).toBeVisible();
});

test("exporting reviewed examples downloads the selected bundle", async ({
    page,
}) => {
    await mockInbox(page, [approved, record("pending", "pending")]);
    const sent: unknown[] = [];
    await page.route("**/v1/traces/exports", (route) => {
        sent.push(route.request().postDataJSON());
        return route.fulfill({ json: { id: "bundle-e2e" } });
    });
    await page.route("**/v1/traces/exports/bundle-e2e", (route) =>
        route.fulfill({ body: "zip", contentType: "application/zip" }),
    );
    await openConnected(page, "/traces");
    await expect(
        page.getByRole("button", { name: "orders.approved", exact: true }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Export examples" }).click();
    const form = page.getByRole("dialog", { name: "Export reviewed examples" });
    await expect(form).toBeVisible();
    await form
        .getByRole("checkbox", { name: /order-review · synthetic/ })
        .check();
    await form
        .getByRole("checkbox", {
            name: "I will manage retention for this downloaded copy",
        })
        .check();
    const download = page.waitForEvent("download");
    await form.getByRole("button", { name: "Download examples" }).click();
    expect((await download).suggestedFilename()).toBe("traces-bundle-e2e.zip");
    expect(sent).toEqual([
        { name: "reviewed-workflow", trace_ids: ["approved"] },
    ]);
    await expect(
        notice(page, "Examples downloaded. Unzip and run:"),
    ).toBeVisible();
    await expect(form).toBeHidden();
});

test("the SDK guide shows the Python example for the chosen delivery", async ({
    page,
}) => {
    await openConnected(page, "/traces");
    await page
        .getByRole("button", { name: "Capture from code or the CLI" })
        .click();
    const guide = page.getByRole("dialog", {
        name: "Connect your application",
    });
    await expect(guide).toBeVisible();
    await expect(guide.getByText("Python SDK")).toBeVisible();
    await guide
        .getByRole("group", { name: "Capture example" })
        .getByRole("radio", { name: "Requests and tool calls" })
        .click();
    await guide
        .getByRole("group", { name: "Trace delivery" })
        .getByRole("radio", { name: "Recover after restart" })
        .click();
    await expect(
        guide.getByText("outbox=TraceOutbox(", { exact: false }),
    ).toBeVisible();
    await guide.getByRole("button", { name: "Close" }).click();
    await expect(guide).toBeHidden();
    await expect(page.getByText("Live updates", { exact: true })).toBeVisible();
});
