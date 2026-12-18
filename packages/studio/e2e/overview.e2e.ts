import type { APIRequestContext, Page } from "@playwright/test";
import {
    callApi,
    connect,
    expectSignedOutGate,
    notice,
    url,
} from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

/** The Overview figures the API reports now, in stat card order. */
async function apiCounts(request: APIRequestContext) {
    const [workspace, environments, reports, workflowReports, endpoints] =
        await Promise.all([
            callApi<{ artifacts: { kind: string }[] }>(
                request,
                "/v1/data/workspace",
            ),
            callApi<{ items: unknown[] }>(request, "/v1/environments"),
            callApi<unknown[]>(request, "/v1/learning/reports"),
            callApi<unknown[]>(request, "/v1/environments/reports"),
            callApi<{ enabled?: boolean }[]>(
                request,
                "/v1/inference/endpoints",
            ),
        ]);
    return {
        datasets: workspace.artifacts.filter((a) => a.kind === "datasets")
            .length,
        environments: environments.items.length,
        evaluations: reports.length + workflowReports.length,
        inference: endpoints.filter((e) => e.enabled).length,
    };
}

async function statValues(page: Page) {
    const cards = page
        .getByRole("region", { name: "Workspace summary" })
        .locator(":scope > *");
    return (await cards.allInnerTexts()).map((text) =>
        text.replace(/\s+/g, " ").trim(),
    );
}

test("the overview shows the workspace's counts and links to its pages", async ({
    page,
    request,
}) => {
    await page.goto(url("/"));
    await expectSignedOutGate(page);
    await expect(
        page.getByRole("region", { name: "Workspace summary" }),
    ).toHaveCount(0);
    await connect(page);
    const details = page.getByRole("button", { name: /Workspace details/ });
    await expect(details).toHaveAttribute("aria-expanded", "false");
    await details.click();
    await expect(details).toHaveAttribute("aria-expanded", "true");

    await expect(
        page
            .getByRole("group", { name: "Overview actions" })
            .getByRole("button", { name: "Add training data" }),
    ).toBeVisible();

    // Every test shares one server, so compare with what the API reports now and
    // refresh until both describe the same moment.
    await expect(async () => {
        const counts = await apiCounts(request);
        await page.getByRole("button", { name: "Refresh workspace" }).click();
        await expect(notice(page, "Workspace refreshed.")).toBeVisible();
        const stats = await statValues(page);
        expect(stats).toHaveLength(4);
        expect(stats[0]).toBe(
            `Datasets ${counts.datasets} ${counts.environments} workflow ${counts.environments === 1 ? "environment" : "environments"}`,
        );
        expect(stats[1]).toMatch(
            /^Training runs (\d+|—) \d+ recorded · \d+ saved drafts?$/,
        );
        expect(stats[2]).toBe(
            `Evaluations ${counts.evaluations} Saved comparison reports`,
        );
        expect(stats[3]).toBe(
            `Inference ${counts.inference} Enabled endpoints · checked on request`,
        );
        await expect(
            page.getByText(`${counts.inference} enabled`, { exact: true }),
        ).toBeVisible();
    }).toPass({ timeout: 20_000 });

    const status = page
        .getByRole("heading", { name: "Workspace status" })
        .locator("xpath=ancestor::*[@data-slot='card'][1]");
    await expect(
        status.getByText(
            /^(Connected|Local test only|Not configured|Not checked|Check failed)$/,
        ),
    ).toBeVisible();
    await expect(status.getByText("Pending reviews")).toBeVisible();
    await expect(
        page.getByRole("link", { name: "Compare models" }),
    ).toBeVisible();

    await page.getByRole("button", { name: "Add training data" }).click();
    const importForm = page.getByRole("dialog", { name: "Import source" });
    await expect(importForm).toBeVisible();
    await importForm.getByRole("button", { name: "Cancel" }).click();
    await expect(importForm).toBeHidden();

    const quick = page.getByRole("navigation", { name: "Quick actions" });
    await quick.getByRole("link", { name: /^Prepare data/ }).click();
    await expect(page).toHaveURL(url("/data"));
    await page.goBack();
    await expect(page).toHaveURL(url("/"));
    await page
        .getByRole("navigation", { name: "Quick actions" })
        .getByRole("link", { name: /^Train a model/ })
        .click();
    await expect(page).toHaveURL(url("/training"));
    await page.goBack();
    await details.click();
    await page.getByRole("link", { name: "Compare models" }).click();
    await expect(page).toHaveURL(url("/evals"));
    await page.goBack();
    await expect(
        page.getByRole("region", { name: "Workspace summary" }),
    ).toBeVisible();
});

test("workspace shortcuts keep labels and counts together in a narrow pane", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    const summary = page.getByRole("region", { name: "Workspace summary" });
    const links = summary.getByRole("link");
    await expect(links).toHaveCount(4);

    for (const width of [650, 390, 320]) {
        await page.setViewportSize({ width, height: 900 });
        const bounds = await links.evaluateAll((items) =>
            items.map((item) => ({
                top: item.getBoundingClientRect().top,
                fits: item.scrollWidth <= item.clientWidth,
            })),
        );
        expect(bounds.every(({ fits }) => fits)).toBe(true);
        expect(new Set(bounds.map(({ top }) => top)).size).toBe(
            width === 650 ? 1 : 2,
        );
        const label = summary.getByText("Training runs", { exact: true });
        expect(
            await label.evaluate((node) => {
                const text = document.createRange();
                text.selectNodeContents(node);
                return text.getClientRects().length;
            }),
        ).toBe(1);
    }
});
