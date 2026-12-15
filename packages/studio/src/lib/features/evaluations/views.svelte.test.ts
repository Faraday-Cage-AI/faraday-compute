import { afterEach, expect, it, vi } from "vitest";
import { page, type Locator } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { openProviderSetup } from "#lib/features/developer/provider-setup.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openLoadHelp } from "./load-help.ts";
import LoadHelpView from "./load-help-view.svelte";
import LoadTestView from "./load-test-view.svelte";
import { openLoadTest, openPolicy, openReport, openScorecard } from "./open.ts";
import PolicyView from "./policy-view.svelte";
import { openReleaseCheck, openReleaseCheckResult } from "./release-check.ts";
import ReleaseCheckView from "./release-check-view.svelte";
import ReportView from "./report-view.svelte";
import ScorecardView from "./scorecard-view.svelte";
import {
    evaluationReport,
    loadTestResult,
    policy,
    scorecard,
} from "./testing/fixtures.ts";
import { plan } from "#lib/features/plans/testing/fixtures.ts";

vi.mock("#lib/features/developer/provider-setup.ts", () => ({
    openProviderSetup: vi.fn(async () => {}),
}));

afterEach(() => {
    vi.unstubAllGlobals();
    vi.mocked(openProviderSetup).mockClear();
});

type Routes = Record<string, () => Response | Promise<Response>>;

function harness(routes: Routes = {}) {
    const h = connectHarness(createHarness());
    h.route = async (url, options) => {
        const key = `${options.method ?? "GET"} ${url}`;
        if (routes[key]) return routes[key]();
        if (url === "/v1/environments")
            return h.response(200, { items: [], errors: [] });
        return h.normal(url);
    };
    return h;
}

function mount(h: Harness, view: Parameters<typeof render>[0]) {
    const context = studioContext(h.studio);
    render(view, {
        props: { detail: h.studio.detail as Detail },
        context,
    });
    render(FormHost, { context });
}

async function fill(form: Locator, values: Record<string, string>) {
    for (const [label, value] of Object.entries(values))
        await form.getByLabelText(label, { exact: true }).fill(value);
}

const sent = (h: Harness, path: string) =>
    JSON.parse(
        String(
            h.calls.find((c) => c.path === path && c.options.method === "POST")
                ?.options.body,
        ),
    );

it("shows a report's models, gates and reasons and downloads it", async () => {
    const report = evaluationReport();
    const h = harness({
        "GET /v1/learning/reports/f00d000001cc": () => h.response(200, report),
    });
    openReport(h.studio, { id: "f00d000001cc" });
    mount(h, ReportView);

    await expect
        .element(page.getByRole("cell", { name: "+10.0 pp" }))
        .toBeVisible();
    await expect.element(page.getByText("Report ID")).toBeVisible();
    await expect.element(page.getByText("85%", { exact: true })).toBeVisible();
    await expect.element(page.getByText("-5.0 pp")).toBeVisible();
    await expect
        .element(page.getByText("score_below_minimum, regression"))
        .toBeVisible();
    await expect
        .element(page.getByText("All configured gates passed."))
        .toBeVisible();
    await expect
        .element(
            page.getByText("With lessons: 1 errors · p95 420 ms · 150 tokens"),
        )
        .toBeVisible();
    expect(h.studio.selected).toEqual({ type: "report", id: "f00d000001cc" });
    expect(h.studio.detail?.title).toBe("Comparison f00d000001");
    await expect
        .element(page.getByText(/This report uses simulated answers/))
        .not.toBeInTheDocument();

    await page
        .getByRole("button", { name: "Complete report and per-case results" })
        .click();
    await expect.element(page.getByText(/"score_gain": -0.05/)).toBeVisible();

    await page.getByRole("button", { name: "Download report" }).click();
    expect(h.downloads.map((d) => d.filename)).toEqual(["f00d000001cc.json"]);
    expect(JSON.parse(await h.downloads[0].blob.text())).toEqual(report);
});

it("warns that a simulated report measures no real model", async () => {
    const h = harness({
        "GET /v1/learning/reports/51mu": () =>
            h.response(
                200,
                evaluationReport({ id: "51mu", transport: "fixture" }),
            ),
    });
    openReport(h.studio, { id: "51mu" });
    mount(h, ReportView);

    await expect
        .element(
            page.getByText(
                "This report uses simulated answers. It does not measure a real model and cannot activate guidance.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByText("Simulated", { exact: true }))
        .toBeVisible();
});

it("drops a report that loads after its view closed", async () => {
    const gate = deferred<Response>();
    const h = harness({
        "GET /v1/learning/reports/late": () => gate.wait(),
    });
    openReport(h.studio, { id: "late" });
    mount(h, ReportView);
    await expect.poll(() => gate.requested).toBe(true);

    openScorecard(h.studio, { id: "other" });
    gate.resolve(h.response(200, evaluationReport({ id: "late" })));
    await new Promise((r) => setTimeout(r, 20));

    expect(h.studio.selected).toBeNull();
    expect(h.studio.detail?.key).toBe("scorecard:other");
});

it("shows an error when the report cannot be read", async () => {
    const h = harness({
        "GET /v1/learning/reports/gone": () =>
            h.response(404, { detail: "Report not found" }),
    });
    openReport(h.studio, { id: "gone" });
    mount(h, ReportView);

    await expect
        .element(page.getByText("This report could not be loaded."))
        .toBeVisible();
});

it("comparing quality and cost without assumptions saves them and creates the scorecard", async () => {
    const h = harness({
        "GET /v1/learning/reports/f00d000001cc": () =>
            h.response(200, evaluationReport()),
        "POST /v1/decisions/policies": () =>
            h.response(201, policy({ id: "new-policy" })),
        "POST /v1/decisions/scorecards": () =>
            h.response(201, scorecard({ id: "new-card" })),
    });
    openReport(h.studio, { id: "f00d000001cc" });
    mount(h, ReportView);

    await page.getByRole("button", { name: "Compare quality & cost" }).click();
    const form = page.getByRole("dialog", {
        name: "Set comparison assumptions",
    });
    await expect.element(form).toBeVisible();
    await expect
        .element(form.getByRole("textbox", { name: "Model 1 · target name" }))
        .toHaveValue("frontier");
    await expect
        .element(form.getByRole("textbox", { name: "Model 2 · model ID" }))
        .toHaveValue("qwen");
    await expect
        .element(form.getByRole("combobox", { name: "Model 2 · type" }))
        .toHaveValue("open_base");
    await fill(form, {
        "Comparison name": "support",
        "Price source": "price page",
        "Model 1 · exact version": "2026-01",
        "Model 2 · exact version": "rev-2",
        "Model 1 · Input price / 1M tokens ($)": "2",
        "Model 1 · Output price / 1M tokens ($)": "8",
        "Model 2 · Input price / 1M tokens ($)": "0",
        "Model 2 · Output price / 1M tokens ($)": "0",
    });
    await form.getByRole("checkbox").click();
    await form.getByRole("button", { name: "Save assumptions" }).click();
    await expect.element(form).not.toBeInTheDocument();

    const body = sent(h, "/v1/decisions/policies");
    expect(body).toMatchObject({
        name: "support",
        monthly_tasks: 10000,
        min_score: 0.9,
        min_samples: 30,
        assumptions_reviewed: true,
    });
    expect(body).not.toHaveProperty("confirmed");
    expect(body.models).toHaveLength(2);
    expect(body.models[0]).toMatchObject({
        target: "frontier",
        model: "gpt-x",
        model_revision: "2026-01",
        category: "frontier_api",
        input_usd_per_million: 2,
        retry_factor: 1,
        amortization_tasks: 10000,
    });
    expect(sent(h, "/v1/decisions/scorecards")).toEqual({
        report_id: "f00d000001cc",
        policy_id: "new-policy",
    });
    expect(h.studio.detail).toMatchObject({
        key: "scorecard:new-card",
        title: "support-scorecard",
        view: "scorecard",
    });
});

it("comparing quality and cost offers saved assumptions for the same models", async () => {
    const h = harness({
        "GET /v1/learning/reports/f00d000001cc": () =>
            h.response(200, evaluationReport()),
        "POST /v1/decisions/scorecards": () =>
            h.response(201, scorecard({ id: "card-2" })),
    });
    h.studio.policies = [
        policy(),
        policy({ id: "other", content: { name: "other", models: [] } }),
    ];
    openReport(h.studio, { id: "f00d000001cc" });
    mount(h, ReportView);

    await page.getByRole("button", { name: "Compare quality & cost" }).click();
    const form = page.getByRole("dialog", { name: "Compare quality & cost" });
    await expect
        .element(
            form.getByText(
                "Uses the saved report. It does not call models or deploy anything. A policy added after testing produces an exploratory scorecard only.",
            ),
        )
        .toBeVisible();
    const select = form.getByRole("combobox", { name: "Cost assumptions" });
    await expect.element(select).toHaveTextContent("support-costs");
    await expect.element(select).not.toHaveTextContent("other");
    await form.getByRole("button", { name: "Create scorecard" }).click();
    await expect.element(form).not.toBeInTheDocument();

    expect(sent(h, "/v1/decisions/scorecards")).toEqual({
        policy_id: "p0110000001a",
        report_id: "f00d000001cc",
    });
    expect(h.studio.detail?.key).toBe("scorecard:card-2");
});

it("saving assumptions without a report opens them", async () => {
    const h = harness({
        "POST /v1/decisions/policies": () =>
            h.response(201, policy({ id: "saved" })),
    });
    const { openNewPolicy } = await import("./policy-form.ts");
    render(FormHost, { context: studioContext(h.studio) });
    openNewPolicy(h.studio);

    const form = page.getByRole("dialog", {
        name: "Set comparison assumptions",
    });
    await expect
        .element(form.getByRole("textbox", { name: "Model 1 · target name" }))
        .toHaveValue("frontier-api");
    await expect
        .element(form.getByRole("textbox", { name: "Model 2 · target name" }))
        .toHaveValue("private-model");
    await fill(form, {
        "Comparison name": "support",
        "Price source": "quote",
        "Model 1 · model ID": "a",
        "Model 1 · exact version": "1",
        "Model 2 · model ID": "b",
        "Model 2 · exact version": "2",
        "Model 1 · Input price / 1M tokens ($)": "1",
        "Model 1 · Output price / 1M tokens ($)": "1",
        "Model 2 · Input price / 1M tokens ($)": "0",
        "Model 2 · Output price / 1M tokens ($)": "0",
    });
    await form.getByRole("checkbox").click();
    await form.getByRole("button", { name: "Save assumptions" }).click();
    await expect.element(form).not.toBeInTheDocument();

    expect(h.studio.detail).toMatchObject({
        key: "policy:saved",
        title: "support-costs",
        view: "policy",
    });
    expect(h.studio.notice.message).toBe(
        "Assumptions saved. Bind this policy when running the comparison.",
    );
    expect(
        h.calls.some(
            (c) =>
                c.path === "/v1/decisions/scorecards" &&
                c.options.method === "POST",
        ),
    ).toBe(false);
});

it("shows a scorecard's recommendation, rows and unknown costs", async () => {
    const h = harness({
        "GET /v1/decisions/scorecards/5c0e000001dd": () =>
            h.response(200, scorecard()),
    });
    openScorecard(h.studio, { id: "5c0e000001dd" });
    mount(h, ScorecardView);

    await expect.element(page.getByText("keep frontier")).toBeVisible();
    await expect
        .element(page.getByText("private below threshold · cost unknown"))
        .toBeVisible();
    await expect
        .element(
            page.getByText(/10,000 tasks \/ month · Prices dated 2026-12-01/),
        )
        .toBeVisible();
    await expect.element(page.getByText("$0.0123")).toBeVisible();
    await expect
        .element(page.getByText("Unknown", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("80.0–95.0%")).toBeVisible();
    await expect.element(page.getByText("With lessons")).toBeVisible();
    await expect
        .element(
            page.getByText(
                "Cost is an estimate using your inputs. No production setting changed.",
            ),
        )
        .toBeVisible();
    expect(h.studio.detail).toMatchObject({
        title: "support-scorecard",
        label: "Quality & cost",
    });
});

it("shows saved assumptions with their CLI binding, reading them when not loaded", async () => {
    const h = harness({
        "GET /v1/decisions/policies/p0110000001a": () =>
            h.response(200, policy()),
    });
    openPolicy(h.studio, { id: "p0110000001a" });
    mount(h, PolicyView);

    await expect
        .element(page.getByText(/--decision-policy p0110000001a --dry-run/))
        .toBeVisible();
    await expect
        .element(page.getByText(/The dry run makes no provider requests\./))
        .toBeVisible();
    expect(h.studio.detail?.title).toBe("support-costs");
    await expect
        .element(page.getByRole("button", { name: "Policy and model costs" }))
        .toBeVisible();
});

it("uses loaded assumptions without a request", async () => {
    const h = harness();
    h.studio.policies = [policy()];
    openPolicy(h.studio, { id: "p0110000001a", name: "support-costs" });
    mount(h, PolicyView);

    await expect
        .element(page.getByText(/--decision-policy p0110000001a/).first())
        .toBeVisible();
    expect(h.calls).toEqual([]);
});

it("shows the share and rate of correct answers in each measured batch", async () => {
    const result = loadTestResult({
        status: "completed",
        batches: [
            {
                target: "small",
                arm: "baseline",
                phase: "measured",
                case_ids: ["a", "b", "c"],
                complete: true,
                accepted_per_second: 4,
                completed_per_second: 6,
                summary: {
                    completed: 3,
                    passed: 2,
                    errors: 1,
                    latency_ms: { p50: 50, p95: 110 },
                },
            },
        ],
    });
    const h = harness({
        "GET /v1/learning/load-tests/10ad000001ee": () =>
            h.response(200, result),
    });
    openLoadTest(h.studio, "10ad000001ee");
    mount(h, LoadTestView);
    await expect.element(page.getByText("66.7%")).toBeVisible();
    await expect.element(page.getByText("4.0 passed")).toBeVisible();
    await expect.element(page.getByText("50.0 / 110.0")).toBeVisible();
});

it("shows an unfinished load test's batches and downloads its results", async () => {
    const h = harness({
        "GET /v1/learning/load-tests/10ad000001ee": () =>
            h.response(200, loadTestResult()),
    });
    openLoadTest(h.studio, "10ad000001ee");
    mount(h, LoadTestView);

    await expect
        .element(page.getByText(/This run has not been finalized\./))
        .toBeVisible();
    await expect
        .element(page.getByText("Incomplete / unknown total"))
        .toBeVisible();
    await expect
        .element(page.getByRole("heading", { name: "Measured batches" }))
        .toBeVisible();
    await expect.element(page.getByText("2 / 3 · partial")).toBeVisible();
    await expect.element(page.getByText("1.3", { exact: true })).toBeVisible();
    await expect
        .element(page.getByText("1 / 1", { exact: true }))
        .not.toBeVisible();
    await page.getByRole("button", { name: "Warmup batches" }).click();
    await expect
        .element(page.getByText("1 / 1", { exact: true }))
        .toBeVisible();
    expect(h.studio.selected).toEqual({
        type: "load-test",
        id: "10ad000001ee",
    });

    await page.getByRole("button", { name: "Refresh results" }).click();
    await expect
        .poll(
            () =>
                h.calls.filter(
                    (c) => c.path === "/v1/learning/load-tests/10ad000001ee",
                ).length,
        )
        .toBe(2);
    await page.getByRole("button", { name: "Download results" }).click();
    expect(h.downloads.map((d) => d.filename)).toEqual(["10ad000001ee.json"]);
});

it("says when a load test has no finalized batches", async () => {
    const h = harness({
        "GET /v1/learning/load-tests/empty": () =>
            h.response(
                200,
                loadTestResult({
                    status: "completed",
                    batches: [],
                    summary: {
                        completed: 0,
                        usage_complete: true,
                        reported_tokens: { prompt: 10, completion: 4 },
                    },
                }),
            ),
    });
    openLoadTest(h.studio, "empty");
    mount(h, LoadTestView);

    await expect
        .element(
            page
                .getByText(
                    "No finalized batches yet. The request journal below includes recorded partial work.",
                )
                .first(),
        )
        .toBeVisible();
    await expect.element(page.getByText("10 input / 4 output")).toBeVisible();
    await expect
        .element(page.getByText(/This run has not been finalized/))
        .not.toBeInTheDocument();
});

it("the load test help shows the benchmark command and opens provider setup", async () => {
    const h = harness();
    openLoadHelp(h.studio);
    mount(h, LoadHelpView);

    await expect
        .element(page.getByText(/uv run faraday learn benchmark CAPABILITY_ID/))
        .toBeVisible();
    await expect
        .element(page.getByText(/uv run faraday learn load-report RUN_ID/))
        .toBeVisible();
    await expect
        .element(page.getByText(/cannot approve a model release\./))
        .toBeVisible();
    await page.getByRole("button", { name: "Set up model providers" }).click();
    expect(openProviderSetup).toHaveBeenCalledWith(h.studio);
});

it("checks release eligibility for the chosen plans without changing production", async () => {
    const h = harness({
        "GET /v1/release-check?model_id=m0de1000001&evaluation_id=e7a1000002":
            () =>
                h.response(200, {
                    eligible: false,
                    score: 0.7,
                    production_changed: false,
                    reasons: ["Score 0.7 is below 0.8"],
                }),
    });
    h.studio.plans = [
        plan({ id: "m0de1000001", spec: { kind: "model", name: "chat" } }),
        plan({
            id: "e7a1000001",
            spec: { kind: "evaluation", name: "old-eval" },
        }),
        plan({
            id: "e7a1000002",
            spec: { kind: "evaluation", name: "new-eval" },
        }),
    ];
    render(FormHost, { context: studioContext(h.studio) });
    openReleaseCheck(h.studio);

    const form = page.getByRole("dialog", {
        name: "Check release eligibility",
    });
    await expect
        .element(
            form.getByText(
                "Collects evaluation results and reads live model readiness. Does not change production traffic.",
            ),
        )
        .toBeVisible();
    await expect
        .element(form.getByRole("combobox", { name: "Baseline evaluation" }))
        .toHaveValue("");
    await form
        .getByRole("combobox", { name: "Evaluation plan" })
        .selectOptions("e7a1000002");
    await form.getByRole("button", { name: "Check eligibility" }).click();
    await expect.element(form).not.toBeInTheDocument();

    expect(h.studio.detail).toEqual({
        key: "release-check",
        title: "Release check",
        label: "Readiness and evaluation",
        view: "release-check",
        params: { model_id: "m0de1000001", evaluation_id: "e7a1000002" },
    });
    mount(h, ReleaseCheckView);
    await expect
        .element(page.getByText("blocked", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Score 0.7 is below 0.8", { exact: true }))
        .toBeVisible();
    await expect.element(page.getByText("0.7", { exact: true })).toBeVisible();
    await expect.element(page.getByText("No", { exact: true })).toBeVisible();
    expect(
        h.calls.filter((c) => c.path.startsWith("/v1/release-check")),
    ).toHaveLength(1);
});

it("a reopened release check reads it again and says when every check passed", async () => {
    const h = harness({
        "GET /v1/release-check?model_id=m&evaluation_id=e&baseline_id=b": () =>
            h.response(200, {
                eligible: true,
                score: 0.9,
                production_changed: false,
                reasons: [],
            }),
    });
    openReleaseCheckResult(h.studio, {
        model_id: "m",
        evaluation_id: "e",
        baseline_id: "b",
    });
    mount(h, ReleaseCheckView);

    await expect
        .element(page.getByText("passed", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("The configured eligibility checks passed."))
        .toBeVisible();
});
