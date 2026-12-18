import { openConnected } from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("finds active models among retired sessions and preserves the chosen baseline through budget review", async ({
    page,
}) => {
    const id = "31ab9001" + "0".repeat(24);
    const managed = "managed-" + id;
    const saved = Array.from({ length: 55 }, (_, index) => {
        const name =
            "managed-" + index.toString(16).padStart(8, "0") + "1".repeat(24);
        return {
            config: { name, model: name, provider: "custom" },
            enabled: false,
        };
    });
    const endpoints = [
        ...saved,
        {
            config: {
                name: managed,
                model: managed,
                provider: "custom",
                aws: { service: "sagemaker" },
            },
            enabled: true,
        },
        {
            config: {
                name: "Returns assistant",
                model: "Qwen3-4B",
                provider: "custom",
            },
            enabled: true,
        },
        {
            config: { name: "GPT", model: "gpt-4.1", provider: "openai" },
            enabled: true,
        },
        {
            config: {
                name: "Claude",
                model: "claude-sonnet-4",
                provider: "anthropic",
            },
            enabled: true,
        },
        {
            config: {
                name: "Gemini",
                model: "gemini-2.5-pro",
                provider: "gemini",
            },
            enabled: true,
        },
    ];
    const tasks = {
        id: "orders",
        name: "Order approvals",
        counts: { dev: 12, test: 24 },
        evidence_kind: "synthetic",
    };
    await page.route("**/v1/environments", (route) =>
        route.fulfill({
            json: {
                items: [
                    tasks,
                    { ...tasks, id: "other", name: "Shipping exceptions" },
                ],
                errors: [],
            },
        }),
    );
    await page.route("**/v1/inference/endpoints", (route) =>
        route.fulfill({
            json: endpoints.map((e) => ({
                ...e,
                requests_remaining: 40,
                budget: {
                    enabled: true,
                    can_dispatch: true,
                    config: { reserve_per_request_usd: "0.01" },
                },
            })),
        }),
    );
    await page.route("**/v1/managed-runs", (route) =>
        route.fulfill({
            json: {
                items: [
                    {
                        id,
                        phase: "serving",
                        request: {
                            name: "Order review",
                            model: "Qwen3-8B",
                            recipe: { method: "sft" },
                        },
                    },
                ],
            },
        }),
    );
    await page.route("**/v1/managed-runs/catalog", (route) =>
        route.fulfill({ json: { models: [] } }),
    );
    const plans: { models: string[] }[] = [];
    await page.route("**/benchmark-plan", (route) => {
        const spec = route.request().postDataJSON();
        plans.push(spec);
        return route.fulfill({
            json: {
                environment_id: tasks.id,
                spec,
                unique_tasks_per_model: 3,
                maximum_model_requests: 9,
                evidence_kind: "synthetic",
                budgets: {
                    pilot: { reserved_usd: "0.20", available_usd: "10.50" },
                },
                worker: {
                    running: true,
                    accepting: true,
                    available_slots: 3,
                    max_active: 3,
                },
            },
        });
    });
    const submissions: string[] = [];
    await page.route("**/v1/environments/*/runs", (route) => {
        submissions.push(route.request().method());
        return route.abort();
    });
    await openConnected(page, "/evals");
    await page.getByRole("button", { name: "New comparison" }).click();
    await page.getByRole("button", { name: /Order approvals/ }).click();
    const dialog = page.getByRole("dialog", { name: "Benchmark models" });
    await expect(dialog).toBeVisible();
    await expect(page.getByRole("dialog")).toHaveCount(1);
    await dialog.getByRole("button", { name: "Cancel" }).click();
    await expect(
        page.getByRole("dialog", { name: "Choose evaluation tasks" }),
    ).toBeVisible();
    await page.getByRole("button", { name: /Order approvals/ }).click();
    const review = dialog.getByRole("button", { name: "Review budget" });
    const search = dialog.getByRole("textbox", { name: "Search models" });
    const check = (name: RegExp) => dialog.getByRole("checkbox", { name });
    await expect(review).toBeDisabled();
    await expect(check(/Order review.*Qwen3-8B/)).toBeVisible();
    await expect(dialog.getByText(/managed-/)).toHaveCount(0);
    await expect(dialog.getByText("Unavailable (55)")).toBeVisible();
    await search.fill(saved[8].config.name);
    await expect(check(/Paused/)).toBeDisabled();
    await search.press("Escape");
    await expect(search).toHaveValue("");
    await expect(dialog).toBeVisible();
    await search.fill("openai");
    await check(/GPT/).press("Space");
    await expect(check(/GPT/)).toBeChecked();
    await search.fill(managed);
    await check(/Order review/).check();
    await search.fill("no-match");
    await dialog.getByRole("button", { name: "Clear search" }).click();
    await check(/Claude/).check();
    await check(/Gemini/).check();
    await expect(check(/Returns assistant/)).toBeDisabled();
    await check(/Gemini/).uncheck();
    await expect(dialog.getByText("3 of 4 selected")).toBeVisible();
    await expect(review).toBeInViewport();
    await expect
        .poll(() => dialog.evaluate((el) => el.scrollWidth - el.clientWidth))
        .toBe(0);
    const initialSize = page.viewportSize();
    await page.setViewportSize({ width: 650, height: 792 });
    await dialog.getByRole("button", { name: "Advanced settings" }).click();
    await expect(review).toBeInViewport();
    await expect(
        dialog.getByRole("textbox", { name: "Search models" }),
    ).toBeInViewport();
    await dialog.getByRole("button", { name: "Advanced settings" }).click();
    if (initialSize) await page.setViewportSize(initialSize);
    await dialog.getByRole("button", { name: "Show selected" }).click();
    await expect(check(/Returns assistant/)).toHaveCount(0);
    await search.fill("Claude");
    await review.click();
    await expect(
        page.getByRole("dialog", { name: "Review comparison" }),
    ).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Edit comparison" }),
    ).toBeVisible();
    const run = page.getByRole("button", { name: "Run comparison" });
    await expect(run).toBeDisabled();
    await expect(run).toBeInViewport();
    expect(plans).toHaveLength(1);
    expect(plans[0].models).toEqual(["GPT", managed, "Claude"]);
    expect(submissions).toEqual([]);
    await page.getByRole("button", { name: "Edit comparison" }).click();
    await expect(check(/Order review/)).toBeChecked();
    await expect(dialog.getByText("3 of 4 selected")).toBeVisible();
    await expect(review).toBeInViewport();
});
