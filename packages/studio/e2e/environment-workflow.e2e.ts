import type { Page } from "@playwright/test";
import { openConnected, uniqueName } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

const id = "e2e0workflow01";

function environmentRecord(name: string) {
    return {
        id,
        name,
        spec: { name, source_ref: "synthetic-export" },
        policy: {
            approved_by: "Ada",
            rights_ref: "synthetic-approval",
            principals: ["ops-reviewers"],
            allowed_uses: ["training", "evaluation"],
        },
        counts: { train: 6, dev: 2, test: 2 },
        group_counts: { train: 3, dev: 1, test: 1 },
        tool_names: ["erp.lookup"],
        metric: "exact_match",
        files: { "train.sft.jsonl": "a".repeat(64) },
        boundary: "Tools use recorded results. Live systems are not called.",
        evidence_kind: "synthetic",
        source_eligibility: {
            state: "independent",
            usable: true,
            reason: "Imported independently of the trace inbox.",
        },
    };
}

const collection = () => ({
    items: [],
    errors: [],
    truncated: false,
    unreadable_records: false,
});

/** Serves one synthetic environment with no saved work and no frozen rules. */
async function mockEnvironment(page: Page, name: string) {
    const origin = new URL(page.url()).origin;
    const record = environmentRecord(name);
    await page.route(`${origin}/v1/environments`, (route) =>
        route.fulfill({ json: { items: [record], errors: [] } }),
    );
    await page.route(`${origin}/v1/environments/${id}`, (route) =>
        route.fulfill({ json: record }),
    );
    await page.route(`${origin}/v1/environments/${id}/activity`, (route) =>
        route.fulfill({
            json: {
                source_eligibility: record.source_eligibility,
                comparisons: collection(),
                drafts: collection(),
                plans: collection(),
                compute: { cluster_configured: false },
                checked_at: new Date().toISOString(),
            },
        }),
    );
    await page.route(
        `${origin}/v1/environments/${id}/evaluation-policies`,
        (route) =>
            route.fulfill({
                json: {
                    test_used: false,
                    policies: [],
                    truncated: false,
                    cost_plans: [],
                    task_set: { tasks: [] },
                    tasks: [],
                },
            }),
    );
}

test("an environment shows its saved work, next step and evaluation rules", async ({
    page,
}) => {
    const name = uniqueName("workflow");
    await page.goto("/studio/environments");
    await mockEnvironment(page, name);
    await openConnected(page, "/environments");

    await page.getByRole("button", { name, exact: true }).click();
    const environment = page.getByRole("dialog", { name });
    await expect(environment.getByText("Workflow environment")).toBeVisible();
    const overview = environment.getByRole("region", {
        name: "Workflow overview",
    });
    await expect(overview.getByText("10 tasks")).toBeVisible();
    await expect(
        overview.getByRole("heading", { name: "Run a baseline" }),
    ).toBeVisible();
    await expect(
        overview.getByRole("button", { name: "Compare models" }),
    ).toBeEnabled();
    await expect(overview.getByText("No comparisons yet.")).toBeVisible();
    await expect(overview.getByText("Not configured")).toBeVisible();

    await environment
        .getByRole("button", { name: "Data, tools and training files" })
        .click();
    await expect(
        environment.getByText("erp.lookup", { exact: true }),
    ).toBeVisible();

    await environment.getByRole("button", { name: "Evaluation rules" }).click();
    const rules = page.getByRole("dialog", { name: "Evaluation rules" });
    await expect(rules.getByText("Final test", { exact: true })).toBeVisible();
    await expect(rules.getByText("No rules saved yet.")).toBeVisible();
    await expect(
        rules.getByRole("button", { name: "Prepare final test" }),
    ).toBeVisible();

    await rules.getByRole("button", { name: "Back to workflow" }).click();
    await expect(page.getByRole("dialog", { name })).toBeVisible();
    await expect(
        page
            .getByRole("dialog", { name })
            .getByRole("heading", { name: "Run a baseline" }),
    ).toBeVisible();
});
