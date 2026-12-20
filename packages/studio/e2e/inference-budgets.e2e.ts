import type { Page } from "@playwright/test";
import { callApi, isPhone, openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

interface Budget {
    config: { name: string; max_usd: string };
    enabled: boolean;
}

/** Opens Inference, then Manage → Budgets. */
async function openBudgets(page: Page) {
    await openConnected(page, "/inference");
    await page.getByRole("button", { name: "Manage" }).click();
    await page.getByRole("menuitem", { name: "Budgets" }).click();
    const dialog = page.getByRole("dialog", { name: "Budgets" });
    await expect(
        dialog.getByText(/This does not cap your AWS bill/),
    ).toBeVisible();
    return dialog;
}

async function expectNoSideScroll(page: Page) {
    if (!isPhone(page)) return;
    const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth - window.innerWidth,
    );
    expect(overflow).toBeLessThanOrEqual(0);
}

test("review the monthly workspace limit from inference without saving", async ({
    page,
}) => {
    const budgets = await openBudgets(page);
    await budgets.getByRole("link", { name: "Workspace budgets" }).click();
    await expect(budgets).toBeHidden();
    const summary = page.getByRole("region", { name: "Monthly budget" });
    await expect(summary.getByText("No monthly limit")).toBeVisible();
    await page.getByRole("button", { name: "Set monthly budget" }).click();
    const dialog = page.getByRole("dialog", { name: "Set monthly budget" });
    await dialog.getByLabel("Monthly limit (USD)").fill("11.50");
    await expectNoSideScroll(page);
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    await expect(summary.getByText("No monthly limit")).toBeVisible();
    await expectNoSideScroll(page);
});

test("Manage → Budgets creates a budget against the server and opens its review", async ({
    page,
    request,
}) => {
    const name = uniqueName("budget");
    const budgets = await openBudgets(page);
    await budgets.getByRole("button", { name: "Create budget" }).click();

    const form = page.getByRole("dialog", {
        name: "Create an inference budget",
    });
    await expect(form.getByLabel("Total allowance (USD)")).toHaveValue("10.00");
    await form.getByLabel("Budget name").fill(name);
    await form.getByLabel("Project").fill("e2e");
    await form.getByLabel("Budget review reference").fill("E2E-REVIEW-1");
    await form.getByRole("button", { name: "Create budget" }).click();
    await expect(form).toBeHidden();

    const review = page.getByRole("dialog", { name });
    const amounts = review.getByRole("region", { name: "Inference budget" });
    await expect(amounts.getByText(`e2e · ${name}`)).toBeVisible();
    await expect(
        amounts.getByText("Available", { exact: true }).last(),
    ).toBeVisible();
    await expect(
        amounts.getByText("of $10.00 lifetime allowance"),
    ).toBeVisible();
    await expect(
        review.getByText("No unreconciled requests on this page."),
    ).toBeVisible();
    await review.getByText("Approval and billing scope").click();
    await expect(review.getByText(/Approval: E2E-REVIEW-1\./)).toBeVisible();
    await expect(
        review.getByRole("button", { name: "Pause budget" }),
    ).toBeVisible();
    await expectNoSideScroll(page);

    const saved = await callApi<Budget>(
        request,
        `/v1/inference/budgets/${name}`,
    );
    expect(Number(saved.config.max_usd)).toBe(10);
    expect(saved.enabled).toBe(true);
});

test("a budget from the list is reviewed and paused with a reason", async ({
    page,
    request,
}) => {
    const name = uniqueName("budget");
    await callApi(request, "/v1/inference/budgets", {
        name,
        project: "e2e",
        max_usd: "5",
        reserve_per_request_usd: "0.5",
        max_concurrency: 2,
        approval_ref: "E2E-REVIEW-2",
    });
    const budgets = await openBudgets(page);
    await budgets.getByRole("button", { name: `Review ${name}` }).click();

    const review = page.getByRole("dialog", { name });
    await expect(
        review.getByText(
            "$0.50 held per request · 0/2 in flight across endpoints",
        ),
    ).toBeVisible();
    await review.getByRole("button", { name: "Pause budget" }).click();

    const pause = page.getByRole("dialog", { name: "Pause budget" });
    await pause.getByRole("button", { name: "Pause budget" }).click();
    await expect(pause).toBeVisible();
    await pause
        .getByLabel("Review reference or reason")
        .fill("E2E pause check");
    await pause.getByRole("button", { name: "Pause budget" }).click();

    await expect(
        page.getByRole("dialog", { name }).getByRole("button", {
            name: "Resume budget",
        }),
    ).toBeVisible();
    await expect(
        page
            .getByRole("region", { name: "Inference budget" })
            .getByText("Paused"),
    ).toBeVisible();
    await expectNoSideScroll(page);

    const saved = await callApi<Budget>(
        request,
        `/v1/inference/budgets/${name}`,
    );
    expect(saved.enabled).toBe(false);
});
