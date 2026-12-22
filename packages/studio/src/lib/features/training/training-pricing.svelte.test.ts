import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { quotePricesMatch } from "./gpu.ts";
import {
    budgetReview,
    gpuRates,
    sagemakerCatalog,
} from "./testing/fixtures.ts";
import TrainingEstimate from "./training-pricing.svelte";
import type { TrainingPricing } from "./training-pricing.ts";

const l4 = "ml.g6.xlarge";
const a10 = "ml.g5.xlarge";

function review() {
    const rates = { ...gpuRates(), serving: { [a10]: "1.3", [l4]: "1.2" } };
    const catalog = sagemakerCatalog({
        compute_rate: {
            hourly_usd: "1.515",
            cleanup_seconds: 1800,
            run_overhead_usd: "0.10",
            instance_types: [l4, a10],
            gpu_rates: rates,
        },
    });
    const request = {
        training_timeout_seconds: 600,
        serving_seconds: 900,
        recipe: { method: "sft" },
    };
    const training_pricing: TrainingPricing = {
        training_seconds: 600,
        serving_seconds: 900,
        cleanup_seconds: 1800,
        overhead_usd: "0.10",
        training: [
            {
                instance_type: a10,
                hourly_usd: "1.1",
                full_stage_usd: "0.833334",
            },
            {
                instance_type: l4,
                hourly_usd: "1.4",
                full_stage_usd: "1.033334",
            },
        ],
        serving: [
            {
                instance_type: l4,
                hourly_usd: "1.2",
                full_stage_usd: "0.900000",
            },
            {
                instance_type: a10,
                hourly_usd: "1.3",
                full_stage_usd: "0.975000",
            },
        ],
        lowest_compute_usd: "1.733334",
        highest_compute_usd: "2.008334",
    };
    return {
        catalog,
        quote: {
            request,
            workflow: budgetReview(0, 0).workflow,
            gpu_rates: rates,
            training_pricing,
        },
    };
}

it("separates the price of evaluation from the training rate even without serving requests", async () => {
    const { catalog, quote } = review();
    expect(quotePricesMatch(catalog, quote)).toBe(true);
    render(TrainingEstimate, { pricing: quote.training_pricing, requests: 0 });
    const summary = page.getByText(/Compute estimate/);
    await expect.element(summary).toHaveTextContent("$1.733334 – $2.008334");
    await summary.click();
    await expect
        .element(page.getByText("Training · 10 min + 30 min cleanup"))
        .toBeVisible();
    await expect
        .element(page.getByText("Evaluation · 15 min + 30 min cleanup"))
        .toBeVisible();
    await expect
        .element(page.getByText(/Training includes a one-time \$0\.1/))
        .toBeVisible();
    await expect
        .element(page.getByText("$0.833334", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("$0.9", { exact: true })).toBeVisible();
});

it("refuses changed windows, mismatched cost totals, reordered options and stale rates", () => {
    const { catalog, quote } = review();
    const terms = quote.training_pricing;
    for (const change of [
        { training_seconds: 700 },
        { cleanup_seconds: 0 },
        { overhead_usd: "0.01" },
        { training: terms.training.toReversed() },
        { serving: [] },
        {
            serving: [
                { ...terms.serving[0], full_stage_usd: "0.8" },
                terms.serving[1],
            ],
        },
        { lowest_compute_usd: "1.733333" },
        { highest_compute_usd: "2.008333" },
    ])
        expect(
            quotePricesMatch(catalog, {
                ...quote,
                training_pricing: { ...terms, ...change },
            }),
        ).toBe(false);
    const pin = { ...quote, request: { ...quote.request, instance_type: l4 } };
    expect(quotePricesMatch(catalog, pin)).toBe(false);
    pin.training_pricing = {
        ...terms,
        training: terms.training.slice(1),
        serving: terms.serving.slice(0, 1),
        lowest_compute_usd: "1.933334",
        highest_compute_usd: "1.933334",
    };
    expect(quotePricesMatch(catalog, pin)).toBe(true);
    catalog.compute_rate!.hourly_usd = "1.39";
    expect(quotePricesMatch(catalog, pin)).toBe(false);
});

it("shows only the cluster's training stage for a reward model", async () => {
    const { quote } = review();
    const catalog = sagemakerCatalog({
        execution: "kubernetes",
        compute_rate: {
            hourly_usd: "0.6",
            cleanup_seconds: 0,
            run_overhead_usd: "0.01",
        },
    });
    const pricing: TrainingPricing = {
        training_seconds: 600,
        serving_seconds: 0,
        cleanup_seconds: 0,
        overhead_usd: "0.01",
        training: [{ hourly_usd: "0.6", full_stage_usd: "0.110000" }],
        serving: [],
        lowest_compute_usd: "0.110000",
        highest_compute_usd: "0.110000",
    };
    const reward = {
        request: { ...quote.request, recipe: { method: "reward" } },
        workflow: { ...quote.workflow, engine: "reward" as const },
        training_pricing: pricing,
    };
    expect(quotePricesMatch(catalog, reward)).toBe(true);
    render(TrainingEstimate, { pricing, requests: 0 });
    await page.getByText(/Compute estimate/).click();
    await expect.element(page.getByText("Cluster · $0.6/h")).toBeVisible();
    await expect.element(page.getByText(/Evaluation/)).not.toBeInTheDocument();
});
