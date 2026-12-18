import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import CorrectionView from "./correction-view.svelte";
import { openCorrection } from "./open.ts";
import { correction, digest, requested, sent } from "./testing/fixtures.ts";
import type { Correction } from "./types.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const path = "/v1/learning/corrections/c0ffee0001aa";

async function show(record: Correction = correction()) {
    const h = connectHarness(createHarness());
    let current = record;
    h.route = async (url, options) => {
        if (url === path) return h.response(200, current);
        if (url === `${path}/review` && options.method === "POST") {
            const body = JSON.parse(String(options.body));
            current = {
                ...current,
                status: body.decision === "approve" ? "approved" : "rejected",
                review: { ...body, at: "2026-12-04T10:00:00+00:00" },
            };
            return h.response(200, current);
        }
        if (url === "/v1/learning/corrections")
            return h.response(200, [current]);
        if (url === "/v1/learning/events/c0ffee0001aa")
            return h.response(200, [
                {
                    at: "2026-12-01T10:00:00+00:00",
                    action: "correction_recorded",
                    detail: { digest },
                },
            ]);
        return h.normal(url);
    };
    openCorrection(h.studio, record);
    const context = studioContext(h.studio);
    render(CorrectionView, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
    await expect
        .element(page.getByText("Corrected answer", { exact: true }))
        .toBeVisible();
    return h;
}

const dialog = () => page.getByRole("dialog");

async function review(
    h: Harness,
    name: string,
    role: "dialog" | "alertdialog",
) {
    await page.getByRole("button", { name }).click();
    const form = page.getByRole(role, { name });
    await expect.element(form).toBeVisible();
    await form.getByRole("textbox", { name: "Reviewer" }).fill("Ada");
    return form;
}

it("shows the correction, both answers and its scope as text", async () => {
    await show(
        correction({
            content: {
                ...correction().content,
                original_output: "<b>Yes</b>, always.",
                lesson: "<img src=x onerror=alert(1)>",
            },
        }),
    );

    await expect
        .element(page.getByText("pending", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("billing", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText('{ "site": "plant-a" }', { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("ticket-42", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Grace", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText(digest, { exact: true }))
        .not.toBeInTheDocument();
    await page.getByRole("button", { name: "Show full digest" }).click();
    await expect.element(page.getByText(digest, { exact: true })).toBeVisible();
    await expect
        .element(page.getByText("<b>Yes</b>, always.", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByText("<img src=x onerror=alert(1)>", { exact: true }),
        )
        .toBeVisible();
    expect(document.querySelector("img, b")).toBeNull();
    await expect
        .element(
            page.getByRole("heading", { level: 3, name: "Original answer" }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { level: 3, name: "Lesson" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { level: 3, name: "Reason" }))
        .toBeVisible();
});

it("a pending correction offers approval and rejection", async () => {
    await show();

    await expect
        .element(page.getByRole("button", { name: "Approve correction" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Reject correction" }))
        .toBeVisible();
    await expect
        .element(page.getByText("Reviewer", { exact: true }))
        .not.toBeInTheDocument();
});

it("approving posts the reviewer and note for the digest, then shows the review", async () => {
    const h = await show();

    const form = await review(h, "Approve correction", "dialog");
    await expect
        .element(form.getByRole("textbox", { name: "Correction digest" }))
        .toHaveValue(digest);
    await expect
        .element(form.getByRole("textbox", { name: "Correction digest" }))
        .toHaveAttribute("readonly");
    await form.getByRole("textbox", { name: "Review note" }).fill("Checked");
    await form
        .getByRole("checkbox", {
            name: "I reviewed the input, changed answer, lesson and scope.",
        })
        .click();
    await form.getByRole("button", { name: "Approve correction" }).click();

    await expect.element(dialog()).not.toBeInTheDocument();
    expect(sent(h, `${path}/review`)).toEqual({
        digest,
        reviewer: "Ada",
        note: "Checked",
        decision: "approve",
    });
    expect(requested(h, "/v1/data/workspace")).toBe(true);
    await expect
        .element(page.getByText("approved", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("Ada", { exact: true })).toBeVisible();
    await expect
        .element(page.getByText("Checked", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Approve correction" }))
        .not.toBeInTheDocument();
    expect(h.studio.notice.message).toBe("Correction approved.");
    expect(h.studio.corrections).toHaveLength(1);
});

it("rejecting asks in an alert dialog and sends the reject decision", async () => {
    const h = await show();

    const form = await review(h, "Reject correction", "alertdialog");
    await form
        .getByRole("checkbox", {
            name: "I reviewed this correction and want to reject it.",
        })
        .click();
    await form.getByRole("button", { name: "Reject correction" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, `${path}/review`)).toEqual({
        digest,
        reviewer: "Ada",
        decision: "reject",
    });
    await expect
        .element(page.getByText("rejected", { exact: true }))
        .toBeVisible();
    expect(h.studio.notice.message).toBe("Correction rejected.");
});

it("a reviewed correction shows its review and no review actions", async () => {
    await show(
        correction({
            status: "approved",
            review: { reviewer: "Ada", decision: "approve", note: "" },
        }),
    );

    await expect
        .element(page.getByText("Reviewer", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("Ada", { exact: true })).toBeVisible();
    await expect
        .element(page.getByText("Decision", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Approve correction" }))
        .not.toBeInTheDocument();
    await expect
        .element(page.getByRole("button", { name: "Reject correction" }))
        .not.toBeInTheDocument();
});

it("lists the audit trail on request", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Audit trail" }).click();

    await expect
        .element(page.getByRole("heading", { level: 3, name: "Audit trail" }))
        .toBeVisible();
    await expect
        .element(page.getByText("correction recorded", { exact: true }))
        .toBeVisible();
    expect(requested(h, "/v1/learning/events/c0ffee0001aa")).toBe(true);
});

it("shows why the correction could not be loaded", async () => {
    const h = connectHarness(createHarness());
    h.route = async (url) =>
        url === path ? h.response(404, { detail: "Not found" }) : h.normal(url);
    openCorrection(h.studio, correction());
    render(CorrectionView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });

    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("This correction could not be loaded.");
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Not found");
});
