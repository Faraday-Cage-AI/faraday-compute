import { trainedModel } from "#lib/features/models/testing/fixtures.ts";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import {
    dataset,
    datasetId,
    datasetManifest,
    requested,
    snapshot,
} from "#lib/features/data/testing/fixtures.ts";
import type { Workspace } from "#lib/features/data/types.ts";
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
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";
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
    workspace?: Partial<Workspace>;
    workflows?: EnvironmentReport[];
    reports?: EvaluationReport[];
    plans?: Plan[];
    scorecards?: Scorecard[];
    policies?: DecisionPolicy[];
    loadTests?: LoadTest[];
}

function show(setup: Setup = {}) {
    const h = connectHarness(createHarness(), setup.workspace);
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

const manifestPath = (id: string) => `/v1/data/artifacts/datasets/${id}`;
const scorePath = (id: string) =>
    `/v1/environments/datasets/${id}/benchmarks?offset=0&limit=10`;
const checkpointPath = (id: string) =>
    "/v1/trained-models?dataset_id=" + id + "&kind=causal-lm&limit=4";
const checkpointPage = (id: string) => ({
    query: "",
    filters: { dataset_id: id, kind: "causal-lm" },
    next_cursor: null,
    errors: [],
    items: [{ ...trainedModel("c"), source: { kind: "datasets", id } }],
});
const datasetButton = (name: RegExp) => panel().getByRole("button", { name });

it("finds an exact dataset version, loads only that version and makes no model requests", async () => {
    const other = "ba".repeat(32);
    const artifacts = [
        snapshot(),
        dataset(),
        dataset({ id: other, project: "shipping" }),
    ];
    const h = show({ workspace: { artifacts, workspace_role: "operator" } });
    h.route = async (url) => {
        if (url === manifestPath(other))
            return h.response(200, datasetManifest({ id: other }));
        if (url === checkpointPath(other))
            return h.response(200, checkpointPage(other));
        if (url === scorePath(other))
            return h.response(200, {
                dataset_id: other,
                next_offset: null,
                model_requests_made: 0,
                items: [
                    {
                        id: "held-out",
                        metric: "exact_match",
                        split: "test",
                        split_size: 3,
                        unique_tasks: 3,
                        comparison_group: "same-tasks",
                        grader: "g1",
                        repetitions: 1,
                        status: "completed",
                        created_at: "2026-12-18T09:30:00Z",
                        rows: ["small", "large"].map((endpoint, i) => ({
                            endpoint,
                            model: endpoint,
                            revision: i
                                ? "ab".repeat(20) + "+" + "cd".repeat(32)
                                : "v1",
                            complete: true,
                            passed: 2 + i,
                            planned_cases: 3,
                            completed_cases: 3,
                            pass_rate: (2 + i) / 3,
                            p50_ms: 120,
                            p95_ms: 220,
                            recorded_usd: null,
                            usd_per_correct: null,
                            tokens: null,
                            warmup_trials: 1,
                        })),
                    },
                ],
            });
        return h.normal(url);
    };
    await tab("Datasets 2").click();
    const search = page.getByRole("searchbox", { name: "Search datasets" });
    await search.fill("shipping");
    expect(datasetButton(/support-evals ops/).elements()).toHaveLength(0);
    expect(h.calls).toEqual([]);
    await datasetButton(/support-evals shipping/).click();
    const scores = panel().getByRole("table", { name: "Saved scores" });
    await expect.element(scores).toBeVisible();
    expect(scores.element().textContent).toContain("66.7%");
    expect(scores.element().textContent).toContain("100.0%");
    expect(scores.element().textContent).toContain("abababab + cdcdcdcd");
    expect(scores.element().textContent).not.toContain("Unknown est.");
    await expect
        .element(
            panel().getByText(/rates\. Tokens and charges include warm-ups/),
        )
        .toBeVisible();
    await expect.element(datasetButton(/^Compare models$/)).toBeVisible();
    h.studio.workspace = {
        ...h.studio.workspace!,
        artifacts: artifacts.map((a) => ({ ...a })),
    };
    await datasetButton(/^View dataset$/).click();
    expect(h.studio.detail?.params).toEqual({ kind: "datasets", id: other });
    expect(h.calls.map((c) => [c.options.method ?? "GET", c.path])).toEqual([
        ["GET", manifestPath(other)],
        ["GET", scorePath(other)],
        ["GET", checkpointPath(other)],
    ]);
});

it("drops late dataset responses and withholds scores for a withdrawn source", async () => {
    const other = "ba".repeat(32);
    const h = show({
        workspace: {
            artifacts: [dataset(), dataset({ id: other, name: "withdrawn" })],
        },
    });
    const gate = deferred<Response>();
    h.route = async (url) => {
        if (url === manifestPath(datasetId)) return gate.wait();
        if (url === manifestPath(other))
            return h.response(
                200,
                datasetManifest({
                    id: other,
                    source_eligibility: {
                        state: "blocked",
                        usable: false,
                        reason: "A source trace was withdrawn.",
                        traces: [],
                    },
                }),
            );
        return h.normal(url);
    };
    await tab("Datasets 2").click();
    await datasetButton(/support-evals/).click();
    await expect.poll(() => gate.requested).toBe(true);
    await datasetButton(/withdrawn/).click();
    gate.resolve(h.response(200, datasetManifest()));
    await expect.element(panel().getByRole("alert")).toBeVisible();
    expect(requested(h, scorePath(datasetId))).toBe(false);
    expect(requested(h, scorePath(other))).toBe(false);
    expect(requested(h, checkpointPath(datasetId))).toBe(false);
    expect(requested(h, checkpointPath(other))).toBe(false);
    expect(datasetButton(/^Compare models$/).elements()).toHaveLength(0);
});

it("rejects mismatched manifests and leaves new comparisons out of viewer results", async () => {
    const h = show({
        workspace: { artifacts: [dataset()], workspace_role: "viewer" },
    });
    let retry = false;
    h.route = async (url) => {
        if (url === manifestPath(datasetId))
            return h.response(
                200,
                datasetManifest({ id: retry ? datasetId : "another-version" }),
            );
        if (url === checkpointPath(datasetId))
            return h.response(200, checkpointPage(datasetId));
        if (url === scorePath(datasetId))
            return h.response(200, {
                dataset_id: datasetId,
                next_offset: null,
                items: [],
                model_requests_made: 0,
            });
        return h.normal(url);
    };
    await tab("Datasets 1").click();
    await datasetButton(/support-evals/).click();
    await expect.element(panel().getByRole("alert")).toBeVisible();
    expect(requested(h, scorePath(datasetId))).toBe(false);
    expect(datasetButton(/^Compare checkpoints$/).elements()).toHaveLength(0);
    retry = true;
    await datasetButton(/support-evals/).click();
    await datasetButton(/support-evals/).click();
    await expect
        .element(panel().getByText(/No benchmark runs saved/))
        .toBeVisible();
    expect(datasetButton(/^Compare models$/).elements()).toHaveLength(0);
    await expect.element(datasetButton(/^Compare checkpoints$/)).toBeVisible();
    h.studio.epoch++;
    await expect
        .element(datasetButton(/support-evals/))
        .toHaveAttribute("aria-expanded", "false");
});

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
