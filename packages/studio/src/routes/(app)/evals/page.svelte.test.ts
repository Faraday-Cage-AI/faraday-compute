import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { startModelComparison } from "#lib/features/environments/comparisons/actions.ts";
import {
    comparison,
    environment,
    environments,
} from "#lib/features/environments/list/testing/fixtures.ts";
import type { EnvironmentReport } from "#lib/features/environments/types.ts";
import {
    evaluationReport,
    loadTest,
    policy,
    scorecard,
} from "#lib/features/evaluations/testing/fixtures.ts";
import type {
    DecisionPolicy,
    EvaluationReport,
    LoadTest,
    Scorecard,
} from "#lib/features/evaluations/types.ts";
import { plan } from "#lib/features/plans/testing/fixtures.ts";
import type { Plan } from "#lib/features/plans/types.ts";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import Page from "./+page.svelte";

vi.mock("#lib/features/environments/comparisons/actions.ts", () => ({
    startModelComparison: vi.fn(),
    compareEnvironment: vi.fn(() => true),
    showEnvironmentPreview: vi.fn(),
}));

beforeEach(async () => {
    await page.viewport(1280, 800);
});

afterEach(() => {
    vi.unstubAllGlobals();
    vi.mocked(startModelComparison).mockClear();
});

interface Setup {
    workflows?: EnvironmentReport[];
    reports?: EvaluationReport[];
    plans?: Plan[];
    scorecards?: Scorecard[];
    policies?: DecisionPolicy[];
    loadTests?: LoadTest[];
}

function show(setup: Setup = {}) {
    const h = connectHarness(createHarness());
    Object.assign(h.studio, {
        page: "evals",
        environments: environments([environment("a", "order-review")]),
        environmentReports: setup.workflows ?? [],
        reports: setup.reports ?? [],
        plans: setup.plans ?? [],
        scorecards: setup.scorecards ?? [],
        policies: setup.policies ?? [],
        loadTests: setup.loadTests ?? [],
    });
    const context = studioContext(h.studio);
    render(Page, { context });
    render(FormHost, { context });
    return h;
}

const tab = (name: string | RegExp) => page.getByRole("tab", { name });
const panel = () => page.getByRole("tabpanel");
const actions = () => page.getByRole("group", { name: "Evaluations actions" });
const tools = () =>
    page.getByRole("button", { name: "Quality, cost and load tests" });

it("test_comparison_search_and_status_do_not_treat_partial_runs_as_success", async () => {
    const h = show({
        workflows: [
            comparison("running", "a", "running"),
            comparison("partial", "a", "interrupted"),
            comparison("done", "a"),
        ],
        reports: [evaluationReport()],
        plans: [
            plan({
                id: "p",
                status: "draft",
                spec: { name: "saved-plan", kind: "evaluation" },
            }),
        ],
    });
    h.studio.consoleLists.environments.status = "finished";

    await expect
        .element(tab("Workflow runs 3"))
        .toHaveAttribute("aria-selected", "true");
    await expect
        .poll(() => panel().getByRole("button", { name: "order-review" }).all())
        .toHaveLength(3);

    await page
        .getByRole("searchbox", { name: "Search comparisons" })
        .fill("unknown");
    await expect
        .element(
            panel().getByRole("heading", { name: "No matching comparisons" }),
        )
        .toBeVisible();

    await tab("Job plans 1").click();
    expect(h.studio.consoleLists.evals.tab).toBe("plans");
    expect(h.studio.filter).toBe("");
    await expect
        .element(
            panel().getByRole("button", { name: "saved-plan", exact: true }),
        )
        .toBeVisible();
    expect(panel().element().textContent).not.toContain("order-review");
    expect(h.calls).toEqual([]);
});

it("counts each tab and changes the page action with it", async () => {
    const h = show({ reports: [evaluationReport()] });

    await expect.element(tab("Workflow runs 0")).toBeVisible();
    await expect.element(tab("Model comparisons 1")).toBeVisible();
    await expect.element(tab("Job plans 0")).toBeVisible();
    await expect
        .element(panel().getByRole("heading", { name: "No comparisons yet" }))
        .toBeVisible();
    await actions().getByRole("button", { name: "New comparison" }).click();
    expect(startModelComparison).toHaveBeenCalledWith(h.studio);

    await tab("Model comparisons 1").click();
    await expect
        .element(
            panel().getByRole("button", { name: "f00d000001", exact: true }),
        )
        .toBeVisible();
    await actions().getByRole("button", { name: "Compare models" }).click();
    expect(h.studio.detail).toMatchObject({ view: "compare-help" });
    h.studio.closeDetail();

    await tab("Job plans 0").click();
    await expect
        .element(actions().getByRole("button", { name: "New evaluation" }))
        .toBeVisible();
    await expect
        .element(panel().getByRole("heading", { name: "No plans yet" }))
        .toBeVisible();
});

it("searches model comparisons by ID, model name and origin and opens a report", async () => {
    const h = show({
        reports: [
            evaluationReport(),
            evaluationReport({
                id: "51mu1a7ed0ff",
                evidence_kind: "synthetic",
                targets: { solo: {} },
            }),
        ],
    });
    await tab("Model comparisons 2").click();
    const search = page.getByRole("searchbox", { name: "Search comparisons" });

    await search.fill("solo");
    await expect
        .element(
            panel().getByRole("button", { name: "51mu1a7ed0", exact: true }),
        )
        .toBeVisible();
    await expect
        .element(
            panel().getByRole("button", { name: "f00d000001", exact: true }),
        )
        .not.toBeInTheDocument();
    await search.fill("customer");
    await expect
        .element(
            panel().getByRole("button", { name: "f00d000001", exact: true }),
        )
        .toBeVisible();
    await search.fill("nothing");
    await expect
        .element(
            panel().getByRole("heading", { name: "No matching comparisons" }),
        )
        .toBeVisible();
    await expect
        .element(panel().getByText("Try a different filter."))
        .toBeVisible();

    await search.fill("");
    await panel()
        .getByRole("button", { name: "View report f00d000001" })
        .click();
    expect(h.studio.detail).toEqual({
        key: "report:f00d000001cc",
        title: "Comparison f00d000001",
        label: "Evaluation report",
        view: "report",
        params: { id: "f00d000001cc" },
    });
    expect(h.calls).toEqual([]);
});

it("keeps quality, cost and load tests in a closed disclosure", async () => {
    const h = show({
        scorecards: [scorecard()],
        policies: [policy()],
        loadTests: [loadTest()],
    });

    await expect.element(tools()).toHaveAttribute("aria-expanded", "false");
    await expect
        .element(page.getByRole("heading", { name: "Quality & cost" }))
        .not.toBeInTheDocument();
    await tools().click();

    await expect
        .element(page.getByRole("heading", { name: "Quality & cost" }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "Compare cost per successful task, including training, idle compute and human review.",
            ),
        )
        .toBeVisible();
    await expect.element(page.getByText("keep frontier")).toBeVisible();
    await page.getByRole("button", { name: "support-scorecard" }).click();
    expect(h.studio.detail).toEqual({
        key: "scorecard:5c0e000001dd",
        title: "support-scorecard",
        label: "Quality & cost",
        view: "scorecard",
        params: { id: "5c0e000001dd" },
    });
    await page
        .getByRole("button", { name: "support-costs · p011000000" })
        .click();
    expect(h.studio.detail).toMatchObject({
        key: "policy:p0110000001a",
        title: "support-costs",
        label: "Saved cost assumptions",
    });

    await expect
        .element(page.getByRole("heading", { name: "Load tests" }))
        .toBeVisible();
    await expect.element(page.getByText(/Simulated/)).toBeVisible();
    await expect
        .element(page.getByText("2 / 4", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("7 / 12", { exact: true }))
        .toBeVisible();
    await page.getByRole("button", { name: "View results 10ad000001" }).click();
    expect(h.studio.detail).toEqual({
        key: "load-test:10ad000001ee",
        title: "Load test results",
        label: "10ad000001",
        view: "load-test",
        params: { id: "10ad000001ee" },
    });
    await page.getByRole("button", { name: "Load test command" }).click();
    expect(h.studio.detail).toEqual({
        key: "load-help",
        title: "Run a load test",
        label: "CLI workflow",
        view: "load-help",
    });
});

it("offers to set up a load test and assumptions when there are none", async () => {
    const h = show();
    await tools().click();

    await expect
        .element(
            page.getByText(
                "Set assumptions before testing, then open a report to create a scorecard.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "No load tests yet" }))
        .toBeVisible();
    await page.getByRole("button", { name: "Set up a load test" }).click();
    expect(h.studio.detail).toMatchObject({ view: "load-help" });

    await page.getByRole("button", { name: "Set cost assumptions" }).click();
    await expect
        .element(
            page.getByRole("dialog", { name: "Set comparison assumptions" }),
        )
        .toBeVisible();
});

it("the release check needs a serving plan and an evaluation plan", async () => {
    const h = show();
    await tools().click();

    await page.getByRole("button", { name: "Release check" }).click();
    expect(h.studio.form).toBeNull();
    expect(h.studio.notice.message).toBe(
        "Create a serving plan and its evaluation before checking release eligibility.",
    );

    h.studio.plans = [
        plan({ id: "m0de1000001", spec: { kind: "model", name: "chat" } }),
        plan({
            id: "e7a1000001",
            spec: { kind: "evaluation", name: "chat-eval" },
        }),
    ];
    await page.getByRole("button", { name: "Release check" }).click();
    await expect
        .element(
            page.getByRole("dialog", { name: "Check release eligibility" }),
        )
        .toBeVisible();
});
