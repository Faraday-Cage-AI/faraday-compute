import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import Capacity from "./capacity.svelte";

const prices = {
    other_hour: 0.25,
    reference_input: 0.1,
    reference_output: 0.5,
    session_s: 3600,
    correct_only: true,
};
function sample(receipt: string, passes: boolean) {
    return {
        receipt,
        traffic: "compact",
        implementation: "direct" as const,
        vcpu: 0.5,
        target_rps: 512,
        wait_ms: 20,
        calls: 100,
        effective_rps: 512,
        requests: 1024,
        correct: 1024,
        p50_ms: 15,
        worst_p95_ms: passes ? 30 : 120,
        p99_ms: 150,
        ready_s: 2,
        cpu_s: 3,
        compute_hour: 0.04,
        network_hour: 0.02,
        cost_hour: 0.36,
        revenue_hour: 1.5,
        max_reserve_hour: 0.34,
        margin: 0.76,
        cost_per_million_tokens: 0.005,
        cost_per_1000_correct: passes ? 0.00081 : 0.00076,
        passes,
        models: {
            [passes ? "luciole-23b" : "qwen3-8b-refit"]: {
                requests: 1024,
                correct: 1024,
                p95_ms: passes ? 30 : 120,
                failures: 0,
            },
        },
    };
}

it("selects a passing measurement, shows the slow run and prices idle time", async () => {
    const paths: string[] = [];
    render(Capacity, {
        prices,
        load: async (path: string) => {
            paths.push(path);
            return {
                available: true as const,
                windows: [sample("abcde", false), sample("fffee", true)],
            };
        },
    });
    const heading = page.getByText(/CPU capacity/);
    await heading.click();
    await expect.element(page.getByText("Luciole 23B")).toBeVisible();
    await expect.element(page.getByText("Slow", { exact: true })).toBeVisible();
    await page.getByRole("button", { name: "Direct · abcde" }).click();
    await expect.element(page.getByText("Qwen3 8B refit")).toBeVisible();
    await page.getByRole("button", { name: /Margin/ }).click();
    await page.getByLabelText("Traffic per paid hour").selectOptions("25");
    await expect.poll(() => paths.at(-1)).toContain("duty=0.25");
    expect(paths[0]).toContain("reserve_hour=0.25");
});
it("keeps workspaces without an installed report clear", async () => {
    render(Capacity, {
        prices,
        load: async () => ({ available: false as const }),
    });
    await expect
        .element(page.getByText(/CPU capacity/))
        .not.toBeInTheDocument();
});
