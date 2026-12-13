import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { cleanup, render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    response,
} from "#lib/test/studio-harness.ts";
import type { BenchmarkPlan, EnvironmentReport } from "../types.ts";
import EvaluationResults from "./evaluation-results.svelte";
import RulesPreview from "./rules-preview.svelte";
import { preview } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

function harness() {
    const h = connectHarness(createHarness());
    h.route = async (url) =>
        url === "/v1/environments/evaluation-policies/rules"
            ? response(200, { id: "rules" })
            : h.normal(url);
    return h;
}

function results(report: EnvironmentReport) {
    const h = harness();
    render(EvaluationResults, {
        props: { report },
        context: studioContext(h.studio),
    });
    return h;
}

function rules(plan: BenchmarkPlan) {
    const h = harness();
    render(RulesPreview, { props: { plan }, context: studioContext(h.studio) });
    return h;
}

it("test_results_distinguish_unavailable_incomplete_failed_and_escape_references", async () => {
    results({});
    expect(document.body.textContent?.trim()).toBe("");
    cleanup();

    results({ evaluation: { state: "unavailable" } });
    await expect
        .element(page.getByText(/Assessment is\s+unavailable/))
        .toBeVisible();
    cleanup();

    const result = {
        state: "assessed",
        name: "<script>bad</script>",
        policy: { id: "rules" },
        evidence_kind: "synthetic",
        exploratory: true,
        independence_ref: "<img src=x>",
        rows: [
            {
                endpoint: "baseline",
                state: "incomplete",
                checks: [
                    {
                        key: "full_cost_per_pass_usd",
                        actual: null,
                        limit: "0.01",
                        state: "unknown",
                    },
                ],
            },
        ],
    };
    const h = results({ evaluation: result });
    await page.getByRole("button", { name: "baseline · Incomplete" }).click();
    await expect
        .element(page.getByRole("cell", { name: "Unknown" }).first())
        .toBeVisible();
    await expect
        .element(page.getByRole("cell", { name: "$0.01" }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "<script>bad</script> · Recorded tasks · synthetic · Exploratory",
            ),
        )
        .toBeVisible();
    await page
        .getByRole("button", { name: "Scope and independence review" })
        .click();
    await expect.element(page.getByText("<img src=x>")).toBeVisible();
    expect(document.querySelector("img, section script")).toBeNull();

    await page.getByRole("button", { name: "Download criteria" }).click();
    await expect
        .poll(() => h.downloads.map((d) => d.filename))
        .toEqual(["evaluation-rules-rules.json"]);
    expect(h.calls.filter((c) => c.options.method === "POST")).toHaveLength(0);
    cleanup();

    results({
        evaluation: {
            ...result,
            rows: [{ ...result.rows[0], state: "failed" }],
        },
    });
    await expect
        .element(
            page.getByRole("button", { name: "baseline · Criteria not met" }),
        )
        .toBeVisible();
    cleanup();

    results({
        evaluation: {
            ...result,
            rows: [{ ...result.rows[0], state: "passed" }],
        },
    });
    await expect
        .element(page.getByRole("button", { name: "baseline · Criteria met" }))
        .toBeVisible();
});

it("test_used_final_partition_has_no_new_run_approval_control", async () => {
    const plan = { ...preview().plan, test_used: true };
    const h = rules(plan);
    await expect
        .element(page.getByRole("heading", { name: "Final test already used" }))
        .toBeVisible();
    expect(
        page.getByRole("button", { name: "Set criteria" }).elements(),
    ).toHaveLength(0);
    await page.getByRole("button", { name: "Saved rules" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "workflow-rules:environment",
    });
});

it("shows frozen rules on a final-test preview and nothing on a development preview", async () => {
    rules({
        ...preview().plan,
        evaluation_policy: {
            id: "rules",
            name: "final-test",
            criteria: { min_pass_rate: "0.5", min_independent_groups: 2 },
        },
    });
    await expect
        .element(page.getByText("final-test · Frozen before this test"))
        .toBeVisible();
    await expect
        .element(page.getByText(/Minimum pass rate 50% · 2 independent groups/))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Download criteria" }))
        .toBeVisible();
    cleanup();

    rules(preview().plan);
    await expect
        .element(page.getByRole("button", { name: "Set criteria" }))
        .toBeVisible();
    cleanup();

    rules({ ...preview().plan, spec: { split: "dev", models: ["a"] } });
    expect(document.body.textContent?.trim()).toBe("");
});
