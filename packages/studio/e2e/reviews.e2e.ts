import type { Locator, Page } from "@playwright/test";
import { notice, openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

async function recordCorrection(page: Page, workflow: string, key: string) {
    await page
        .getByRole("group", { name: "Reviews actions" })
        .getByRole("button", { name: "Record correction" })
        .click();
    const form = page.getByRole("dialog", { name: "Record correction" });
    const fill = (name: string, value: string) =>
        form.getByRole("textbox", { name, exact: true }).fill(value);
    await fill("Workflow", workflow);
    await fill("Lesson key", key);
    await fill("Scope", '{"site":"plant-a"}');
    await fill("Input", "Can I get a refund after 40 days?");
    await fill("Original answer", "Yes, always.");
    await fill("Corrected answer", "Only within 30 days.");
    await fill("Lesson", "Refunds are limited to 30 days.");
    await fill("Reason", "The refund policy changed.");
    await fill("Source reference", "ticket-42");
    await fill("Submitted by", "Grace");
    await form.getByRole("button", { name: "Record correction" }).click();
    await expect(form).toBeHidden();
    await expect(
        notice(page, "Correction recorded. Review is pending."),
    ).toBeVisible();
    const detail = page.getByRole("dialog", { name: key });
    await expect(detail.getByText("pending", { exact: true })).toBeVisible();
    return detail;
}

async function review(
    page: Page,
    detail: Locator,
    decision: "Approve correction" | "Reject correction",
    confirmation: string,
) {
    await detail.getByRole("button", { name: decision }).click();
    const form = page.getByRole(
        decision === "Approve correction" ? "dialog" : "alertdialog",
        { name: decision },
    );
    await expect(form).toBeVisible();
    await form.getByRole("textbox", { name: "Reviewer" }).fill("Ada");
    await form.getByRole("checkbox", { name: confirmation }).click();
    await form.getByRole("button", { name: decision }).click();
    await expect(form).toBeHidden();
}

test("records, reviews and builds a lesson set, then previews, exports and rejects", async ({
    page,
}) => {
    const workflow = uniqueName("billing");
    const key = uniqueName("refund-policy");
    const name = uniqueName("refund-rules");
    await openConnected(page, "/reviews");

    let detail = await recordCorrection(page, workflow, key);
    await page.keyboard.press("Escape");
    await expect(detail).toBeHidden();
    const corrections = page.getByRole("tabpanel");
    await page
        .getByRole("searchbox", { name: "Filter by name, workflow or ID" })
        .fill(workflow);
    await expect(
        corrections.getByRole("button", { name: key, exact: true }),
    ).toBeVisible();

    await corrections.getByRole("button", { name: `Review ${key}` }).click();
    detail = page.getByRole("dialog", { name: key });
    await review(
        page,
        detail,
        "Approve correction",
        "I reviewed the input, changed answer, lesson and scope.",
    );
    await expect(notice(page, "Correction approved.")).toBeVisible();
    await expect(detail.getByText("approved", { exact: true })).toBeVisible();
    await expect(
        detail.getByRole("button", { name: "Approve correction" }),
    ).toBeHidden();
    await page.keyboard.press("Escape");
    await expect(detail).toBeHidden();

    await page
        .getByRole("group", { name: "Reviews actions" })
        .getByRole("button", { name: "Build lesson set" })
        .click();
    const build = page.getByRole("dialog", { name: "Build lesson set" });
    await build.getByRole("textbox", { name: "Lesson set name" }).fill(name);
    await build
        .getByRole("combobox", { name: "Workflow" })
        .selectOption(workflow);
    await build
        .getByRole("checkbox", { name: new RegExp(`^${key} · ${workflow} · `) })
        .click();
    await build.getByRole("button", { name: "Build version" }).click();
    await expect(build).toBeHidden();
    await expect(notice(page, "Draft lesson set created.")).toBeVisible();
    detail = page.getByRole("dialog", { name });
    await expect(detail.getByText("Lesson set · version 1")).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(detail).toBeHidden();

    await expect(
        page.getByRole("tab", { name: /^Lesson sets/ }),
    ).toHaveAttribute("aria-selected", "true");
    const lessonSets = page.getByRole("tabpanel");
    await expect(
        lessonSets.getByRole("button", { name, exact: true }),
    ).toBeVisible();
    await lessonSets.getByRole("button", { name: `Open ${name}` }).click();
    await expect(detail.getByText("draft", { exact: true })).toBeVisible();
    await expect(
        detail.getByRole("heading", { level: 4, name: key }),
    ).toBeVisible();

    const [download] = await Promise.all([
        page.waitForEvent("download"),
        detail.getByRole("button", { name: "Download bundle" }).click(),
    ]);
    expect(download.suggestedFilename()).toBe(`${name}-v1.zip`);
    await expect(notice(page, `Export prepared: ${name}-v1.zip`)).toBeVisible();

    await detail.getByRole("button", { name: "Preview scope" }).click();
    const preview = page.getByRole("dialog", {
        name: "Preview scoped lessons",
    });
    await preview
        .getByRole("textbox", { name: "Scope" })
        .fill('{"site":"plant-a"}');
    await preview.getByRole("button", { name: "Preview lessons" }).click();
    await expect(preview).toBeHidden();
    await expect(
        detail.getByRole("heading", { name: "1 matching lessons" }),
    ).toBeVisible();
    await expect(detail.getByText("draft", { exact: true })).toBeVisible();

    await detail.getByRole("button", { name: "Audit trail" }).click();
    await expect(
        detail.getByRole("heading", { level: 3, name: "Audit trail" }),
    ).toBeVisible();
    await expect(
        detail.getByText("capability built", { exact: true }),
    ).toBeVisible();
    await page.keyboard.press("Escape");
    await expect(detail).toBeHidden();

    await page.getByRole("tab", { name: /^Corrections/ }).click();
    const second = uniqueName("late-fees");
    detail = await recordCorrection(page, workflow, second);
    await review(
        page,
        detail,
        "Reject correction",
        "I reviewed this correction and want to reject it.",
    );
    await expect(notice(page, "Correction rejected.")).toBeVisible();
    await expect(detail.getByText("rejected", { exact: true })).toBeVisible();
    await expect(detail.getByText("Reviewer", { exact: true })).toBeVisible();
});
