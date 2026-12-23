import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import {
    openComparisonRequest,
    openEnvironmentReport,
    openPairedResults,
} from "../open.ts";
import { showEnvironmentPreview, startModelComparison } from "./actions.ts";
import { comparisonDetailViews } from "./detail-views.ts";
import { pairedPath } from "./paired.ts";
import { reportPath } from "./report-poll.svelte.ts";
import RequestLog from "./request-log.svelte";
import {
    acceptingWorker,
    endpoint,
    environment,
    paired,
    plan,
    report,
    requestEntry,
    runId,
} from "./testing/fixtures.ts";
import type { ComparisonWorker } from "./types.ts";

afterEach(() => {
    resetShell();
    vi.unstubAllGlobals();
});

const writes = (h: Harness) =>
    h.calls.filter((c) => c.options.method && c.options.method !== "GET");

async function setup() {
    const h = connectHarness(createHarness());
    h.studio.endpoints = [endpoint("baseline", { model: "local" })];
    const screen = await render(DetailHost, {
        props: { views: comparisonDetailViews },
        context: studioContext(h.studio),
    });
    return { h, screen };
}

const dialog = () => page.getByRole("dialog");
const other = { key: "other", title: "Other", label: "", view: "unknown" };

it("test_preview_requires_available_worker_and_escapes_diagnostics", async () => {
    const { h, screen } = await setup();
    const unavailable: (ComparisonWorker | null)[] = [
        null,
        { running: false, accepting: false },
        {
            running: true,
            accepting: false,
            active: 4,
            queued: 3,
            max_active: 4,
            available_slots: 0,
        },
    ];
    for (const worker of unavailable) {
        showEnvironmentPreview(h.studio, "env", plan({ worker }));
        await expect
            .element(dialog().getByRole("button", { name: "Refresh preview" }))
            .toBeVisible();
        expect(
            dialog().getByRole("button", { name: "Run comparison" }).query(),
        ).toBeNull();
    }
    showEnvironmentPreview(
        h.studio,
        "env",
        plan({ worker: acceptingWorker() }),
    );
    await expect
        .element(dialog().getByRole("button", { name: "Run comparison" }))
        .toBeVisible();
    expect(h.studio.environmentPreview?.started).toBe(false);

    showEnvironmentPreview(
        h.studio,
        "env",
        plan({
            blockers: ["<img>"],
            issues: [
                { message: "<img>", next_step: "<script>", endpoint: "<bad>" },
            ],
        }),
    );
    await expect.element(dialog().getByText("<bad> · <img>")).toBeVisible();
    await expect.element(dialog().getByText("<script>")).toBeVisible();
    expect(
        dialog().getByRole("button", { name: "Run comparison" }).query(),
    ).toBeNull();
    const container = screen.baseElement;
    expect(container.querySelector("dialog img, [role=dialog] img")).toBeNull();
    expect(container.querySelector("[role=dialog] script")).toBeNull();
    expect(container.querySelector("[role=dialog] bad")).toBeNull();
    expect(writes(h)).toEqual([]);
});

it("shows a monthly budget refusal separately from the larger endpoint allowance", async () => {
    const { h } = await setup();
    const issue = {
        code: "monthly_budget",
        budget: "project",
        message: "The monthly budget cannot cover these requests.",
    };
    showEnvironmentPreview(
        h.studio,
        "env",
        plan({ blockers: [issue.message], issues: [issue] }),
    );
    await expect
        .element(dialog().getByText(/Monthly project limit/))
        .toBeVisible();
    await expect.element(dialog().getByText(issue.message)).toBeVisible();
    await expect
        .element(dialog().getByText("$10.00 available"))
        .not.toBeInTheDocument();
    await expect
        .element(dialog().getByText(/needed ·/))
        .not.toBeInTheDocument();

    showEnvironmentPreview(
        h.studio,
        "env",
        plan({
            blockers: [issue.message],
            issues: [
                {
                    ...issue,
                    budget: "workspace",
                    available_usd: "0.499999",
                    required_usd: "0.500000",
                },
            ],
        }),
    );
    await expect
        .element(dialog().getByText(/Monthly workspace limit/))
        .toBeVisible();
    await expect
        .element(dialog().getByText("$0.50 needed · $0.499999 available"))
        .toBeVisible();
    await expect
        .element(dialog().getByText("No funds were reserved for this request."))
        .toBeVisible();
    expect(writes(h)).toEqual([]);
});

it("sends personal keys once and clears them when the run is submitted", async () => {
    const { h } = await setup();
    h.route = async (path) =>
        path === "/v1/environments/env/runs"
            ? h.response(500, { detail: "Request failed" })
            : h.normal(path);
    showEnvironmentPreview(
        h.studio,
        "env",
        plan({
            spec: {
                models: ["baseline"],
                split: "dev",
                protocol: "json_actions",
                personal_providers: ["openai"],
            },
        }),
    );
    const key = dialog().getByLabelText("OpenAI API key");
    await expect.element(key).toBeVisible();
    await dialog()
        .getByRole("checkbox", { name: /I approve these destinations/ })
        .click();
    await dialog().getByRole("button", { name: "Run comparison" }).click();
    await expect.element(key).toHaveFocus();
    expect(writes(h)).toEqual([]);

    await key.fill("sk-personal");
    await dialog().getByRole("button", { name: "Run comparison" }).click();
    await expect
        .element(
            dialog().getByText(
                "Submission outcome is unknown. Check the saved report before starting another run.",
            ),
        )
        .toBeVisible();
    const sent = writes(h);
    expect(sent).toHaveLength(1);
    expect(sent[0].options.headers).toMatchObject({
        "Idempotency-Key": h.studio.environmentPreview?.runId,
        "X-Faraday-OpenAI-Key": "sk-personal",
    });
    await expect.element(key).toHaveValue("");
    await expect.element(key).toBeDisabled();
    await expect
        .element(dialog().getByRole("button", { name: "Run comparison" }))
        .toBeDisabled();
    expect(JSON.stringify(h.studio.environmentPreview)).not.toContain(
        "sk-personal",
    );
});

it("test_request_evidence_is_bounded_escaped_and_navigation_never_retries", async () => {
    const entries = Array.from({ length: 12 }, (_, i) =>
        requestEntry({ id: `r${i}` }),
    );
    const saved = report("completed", 0, {
        request_costs: {
            held_usd: "0",
            recorded_charges_usd: "0",
            awaiting_charge_review: 0,
            unrecorded_accounting: 1,
        },
        request_evidence: entries,
    });
    const h = connectHarness(createHarness());
    const log = await render(RequestLog, {
        props: { report: saved },
        context: studioContext(h.studio),
    });
    await expect
        .element(page.getByText(/Latest 10 of 12 recorded\s+attempts/))
        .toBeVisible();
    await expect.element(page.getByText(/incomplete ledger/)).toBeVisible();
    expect(
        page.getByRole("button", { name: "Inspect request" }).elements(),
    ).toHaveLength(10);
    expect(log.container.querySelector("img, bad")).toBeNull();
    await page.getByRole("button", { name: "Inspect request" }).first().click();
    expect(h.studio.detail).toMatchObject({
        key: `comparison-request:${runId}:r11`,
        params: { id: runId, request: "r11" },
    });
    await log.unmount();

    const { h: shown, screen } = await setup();
    let gate = deferred<Response>();
    shown.route = async (path) =>
        path === reportPath(runId) ? gate.wait() : shown.normal(path);
    openComparisonRequest(shown.studio, runId, "r11");
    await vi.waitFor(() => expect(gate.requested).toBe(true));
    shown.studio.openDetail(other);
    gate.resolve(shown.response(200, saved));
    await new Promise((r) => setTimeout(r, 0));
    expect(shown.studio.detail?.key).toBe("other");
    expect(screen.baseElement.textContent).not.toContain("Back to comparison");

    gate = deferred<Response>();
    openComparisonRequest(shown.studio, runId, "r11");
    await vi.waitFor(() => expect(gate.requested).toBe(true));
    gate.resolve(shown.response(200, saved));
    await expect.element(dialog().getByText(/rejected before/)).toBeVisible();
    await expect
        .element(
            dialog().getByText(
                "There is no recorded reservation to reconcile for this attempt.",
            ),
        )
        .toBeVisible();
    expect(screen.baseElement.querySelector("[role=dialog] img")).toBeNull();
    await dialog().getByRole("button", { name: "Back to comparison" }).click();
    expect(shown.studio.detail?.key).toBe(`environment-report:${runId}`);
    expect(writes(shown)).toEqual([]);
});

it("test_closed_replaced_or_disconnected_results_never_reopen", async () => {
    const { h, screen } = await setup();
    for (const change of [
        (harness: Harness) => harness.studio.closeDetail(),
        (harness: Harness) => harness.studio.openDetail(other),
        (harness: Harness) => {
            harness.studio.epoch++;
            harness.studio.disconnect(false);
        },
    ]) {
        connectHarness(h);
        const gate = deferred<Response>();
        h.route = async (path) =>
            path.startsWith(pairedPath(runId)) ? gate.wait() : h.normal(path);
        openPairedResults(h.studio, runId);
        await vi.waitFor(() => expect(gate.requested).toBe(true));
        change(h);
        const after = h.studio.detail?.key ?? null;
        gate.resolve(h.response(200, paired()));
        await new Promise((r) => setTimeout(r, 0));
        expect(h.studio.detail?.key ?? null).toBe(after);
        expect(screen.baseElement.textContent).not.toContain(
            "independent groups",
        );
    }
    expect(writes(h)).toEqual([]);
});

it("test_change_baseline_and_export_keep_exact_snapshot_without_dispatch", async () => {
    const { h } = await setup();
    const reads: string[] = [];
    h.route = async (path) => {
        if (path.startsWith(pairedPath(runId))) {
            reads.push(path);
            const data = paired();
            return h.response(200, {
                ...data,
                baseline: path.includes("baseline=") ? "candidate" : "baseline",
            });
        }
        return h.normal(path);
    };
    openPairedResults(h.studio, runId);
    await expect
        .element(dialog().getByRole("button", { name: "Update comparison" }))
        .toBeVisible();
    expect(reads).toEqual([pairedPath(runId)]);
    await expect
        .element(dialog().getByText(/2 independent groups/))
        .toBeVisible();
    await expect
        .element(dialog().getByText(/at least 20 groups/))
        .toBeVisible();
    await expect.element(dialog().getByText("+50.0 pp")).toBeVisible();
    expect(dialog().element().querySelector("img")).toBeNull();

    await dialog().getByRole("button", { name: "Download comparison" }).click();
    expect(h.downloads.map((d) => d.filename)).toEqual([
        `paired-comparison-${runId}.json`,
    ]);
    expect(JSON.parse(await h.downloads[0].blob.text()).baseline).toBe(
        "baseline",
    );

    await dialog()
        .getByRole("combobox", { name: "Baseline" })
        .selectOptions("candidate");
    await dialog().getByRole("button", { name: "Update comparison" }).click();
    await vi.waitFor(() =>
        expect(reads).toEqual([
            pairedPath(runId),
            pairedPath(runId, "candidate"),
        ]),
    );
    await expect
        .element(dialog().getByRole("combobox", { name: "Baseline" }))
        .toHaveValue("candidate");

    h.studio.closeDetail();
    await expect.element(dialog()).not.toBeInTheDocument();
    expect(h.downloads).toHaveLength(1);
    expect(writes(h)).toEqual([]);
});

it("offers next steps when a comparison cannot open its form yet", async () => {
    const { h } = await setup();
    h.studio.endpoints = [];
    startModelComparison(h.studio);
    await expect
        .element(dialog().getByRole("link", { name: "Add a model" }))
        .toBeVisible();
    await expect
        .element(dialog().getByRole("link", { name: "View models" }))
        .toBeVisible();

    h.studio.endpoints = [endpoint("baseline", { model: "local" })];
    h.studio.environments = { items: [], errors: [] };
    startModelComparison(h.studio);
    await expect
        .element(dialog().getByRole("button", { name: "Use sample tasks" }))
        .toBeVisible();
    await expect
        .element(dialog().getByRole("button", { name: "Import workflow" }))
        .toBeVisible();

    h.studio.environments = {
        items: [
            environment("a", "First tasks"),
            environment("b", "Second tasks"),
            environment("c", "Withdrawn tasks", false),
        ],
        errors: [],
    } as unknown as typeof h.studio.environments;
    startModelComparison(h.studio, "baseline");
    await expect.element(dialog().getByText("First tasks")).toBeVisible();
    await expect.element(dialog().getByText("Second tasks")).toBeVisible();
    expect(dialog().getByText("Withdrawn tasks").query()).toBeNull();
    await dialog()
        .getByRole("button", { name: /Second tasks/ })
        .click();
    expect(h.studio.form?.title).toBe("Benchmark models");
    expect(
        h.studio.form?.fields.find((f) => f.name === "models")?.value,
    ).toEqual(["baseline"]);
    expect(writes(h)).toEqual([]);
});

it("keeps the missed endpoint when refreshing a saved report", async () => {
    const { h } = await setup();
    let reads = 0;
    h.route = async (path) =>
        path === reportPath(runId)
            ? h.response(
                  200,
                  report("completed", 2, {
                      cases: [
                          {
                              model: "baseline",
                              task_id: "miss-" + ++reads,
                              passed: false,
                              status: "completed",
                          },
                          {
                              model: "candidate",
                              task_id: "other",
                              passed: false,
                              status: "completed",
                          },
                      ],
                  }),
              )
            : h.normal(path);
    openEnvironmentReport(h.studio, runId, "baseline");
    const misses = () => dialog().getByRole("region", { name: "Missed tasks" });
    await expect.element(misses()).toHaveTextContent("miss-1");
    await dialog().getByRole("button", { name: "Refresh report" }).click();
    await expect.element(misses()).toHaveTextContent("miss-2");
    expect(misses().element().textContent).not.toContain("other");
});

it("follows an active report and offers a new review once it finishes", async () => {
    const { h } = await setup();
    let saved = report("running", 1);
    h.route = async (path) =>
        path === reportPath(runId) ? h.response(200, saved) : h.normal(path);
    openEnvironmentReport(h.studio, runId);
    await expect
        .element(dialog().getByRole("group", { name: "Comparison actions" }))
        .toBeVisible();
    expect(
        dialog()
            .getByRole("button", { name: "Review a new comparison" })
            .query(),
    ).toBeNull();
    await vi.waitFor(() =>
        expect(h.readTimers().map(([, t]) => t.delay)).toContain(1000),
    );

    saved = report("completed", 2);
    await h.tick();
    await expect
        .element(
            dialog().getByRole("button", { name: "Review a new comparison" }),
        )
        .toBeVisible();
    expect(h.readTimers()).toEqual([]);

    await dialog().getByRole("button", { name: "Download report" }).click();
    await vi.waitFor(() =>
        expect(h.downloads.map((d) => d.filename)).toEqual([
            `workflow-report-${runId}.json`,
        ]),
    );
    await dialog()
        .getByRole("button", { name: "Review a new comparison" })
        .click();
    expect(h.studio.form?.title).toBe("Benchmark models");
    expect(writes(h)).toEqual([]);
});

it("test_unfinished_comparison_does_not_claim_zero_usage_or_cost", async () => {
    const { h } = await setup();
    const pendingCase = {
        model: "baseline",
        task_id: "task",
        status: "pending",
        tokens: 0,
        usage_complete: true,
        estimated_token_cost_usd: 0,
    };
    let saved = report("incomplete", 0, {
        status: "incomplete",
        cases: [pendingCase],
        request_accounting: { pending: 1 },
    });
    h.route = async (path) =>
        path === reportPath(runId) ? h.response(200, saved) : h.normal(path);
    openEnvironmentReport(h.studio, runId);
    const outcomes = () =>
        dialog().getByRole("table", { name: "Task outcomes" });
    await expect.element(outcomes()).toBeVisible();
    const cells = () =>
        [...outcomes().element().querySelectorAll("tbody td")].map((td) =>
            td.textContent?.trim(),
        );
    expect(cells().slice(2)).toEqual(["Unknown", "Unknown"]);
    expect(dialog().element().textContent).not.toContain("older run");

    saved = report("incomplete", 0, {
        status: "incomplete",
        cases: [{ ...pendingCase, status: "completed" }],
        request_accounting: { pending: 0 },
    });
    h.studio.openDetail(other);
    openEnvironmentReport(h.studio, runId);
    await vi.waitFor(() => expect(cells().slice(2)).toEqual(["0", "$0"]));
});

it("offers the request's budget review and keeps the way back to the comparison", async () => {
    const { h } = await setup();
    const saved = report("completed", 1, {
        request_evidence: [
            requestEntry({ id: "r1", review_budget: "approved" }),
            requestEntry({ id: "r2", review_budget: undefined }),
        ],
    });
    h.route = async (path) =>
        path === reportPath(runId) ? h.response(200, saved) : h.normal(path);
    openComparisonRequest(h.studio, runId, "r2");
    await expect
        .element(dialog().getByRole("button", { name: "Back to comparison" }))
        .toBeVisible();
    await expect.element(dialog().getByText("Attempt ID")).toBeVisible();
    expect(
        dialog().getByRole("button", { name: "Review budget" }).query(),
    ).toBeNull();

    openComparisonRequest(h.studio, runId, "r1");
    await dialog().getByRole("button", { name: "Review budget" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "inference-budget:approved",
        view: "inference-budget",
        params: { name: "approved", runId },
    });
    expect(writes(h)).toEqual([]);
});

it("reviews exact prompt changes and shows the verified choice separately from the baseline", async () => {
    const { h } = await setup();
    const configured = plan({
        spec: {
            models: ["baseline"],
            split: "dev",
            protocol: "direct_answer",
            prompt_search: true,
        },
        maximum_model_requests: 9,
        batches: [
            { id: 0, variant: "original", prompt_prefix: "" },
            {
                id: 1,
                variant: "concise",
                prompt_prefix: "Return only the answer.\n\n",
            },
            {
                id: 2,
                variant: "format",
                prompt_prefix: "Reply in the requested format.\n\n",
            },
        ],
    });
    showEnvironmentPreview(h.studio, "env", configured);
    const region = () =>
        dialog().getByRole("region", { name: "Prompt search" });
    await expect
        .element(region().getByText("Return only the answer."))
        .toBeVisible();
    const record = report("completed", 6, {
        plan: configured,
        prompt_search: {
            complete: true,
            selected: "concise",
            prefix: "Return only the answer.\n\n",
            reason: "perfect",
            rounds: [
                {
                    variant: "original",
                    passed: 1,
                    lost: 0,
                    accepted: true,
                    elapsed_ms: 2400,
                },
                {
                    variant: "concise",
                    passed: 3,
                    lost: 0,
                    accepted: true,
                    elapsed_ms: 1200,
                },
            ],
        },
    });
    h.route = async (path) =>
        path === reportPath(runId) ? h.response(200, record) : h.normal(path);
    openEnvironmentReport(h.studio, runId);
    await expect.element(region().getByText(/3 \/ 3 passed/)).toBeVisible();
    await expect.element(region().getByText("Skipped")).toBeVisible();
    await expect
        .element(region().getByRole("button", { name: "Copy prompt prefix" }))
        .toBeVisible();
    expect(writes(h)).toEqual([]);
});

it("rechecks the deadline and baseline from saved trials without starting a job", async () => {
    const { h } = await setup();
    const saved = report("completed", 10, {
        plan: plan({
            spec: {
                models: ["current", "candidate"],
                split: "dev",
                task_deadline_ms: 2000,
            },
        }),
        comparison_metrics: {
            rows: [{ model: "current" }, { model: "candidate" }],
        },
    });
    const reads: string[] = [];
    h.route = async (path) => {
        if (path === reportPath(runId)) return h.response(200, saved);
        if (!path.startsWith(reportPath(runId) + "/task-economics?"))
            return h.normal(path);
        reads.push(path);
        const q = new URLSearchParams(path.split("?")[1]);
        const baseline = q.get("baseline");
        const deadline = Number(q.get("deadline_ms"));
        const blank = {
            usd_per_success: null,
            total_usd: null,
            warmup_usd: null,
            savings_pct: null,
        };
        const rows = [
            baseline,
            baseline === "current" ? "candidate" : "current",
        ].map((model, i) => ({
            model,
            correct: 4,
            correct_on_time: i ? 3 : 4,
            correct_late: i ? 1 : 0,
            missed: 1,
            p95_ms: 2340,
            gained: 0,
            lost: i,
            regressions: i
                ? [
                      {
                          task_id: "stock-check-123",
                          repetition: 1,
                          reason: "late",
                      },
                  ]
                : [],
            prices: {
                plan: blank,
                recorded: blank,
                tokens: {
                    total_usd: i ? "0.0015" : "0.004",
                    warmup_usd: "0",
                    usd_per_success: i ? "0.0005" : "0.001",
                    savings_pct: i ? 50 : null,
                },
            },
        }));
        return h.response(200, {
            state: "analysed",
            run_id: runId,
            baseline,
            deadline_ms: deadline,
            planned_deadline_ms: 2000,
            matches_plan: deadline === 2000,
            groups: 5,
            tasks_per_model: 5,
            trials_per_model: 5,
            rows,
            cost_assumptions: { state: "missing" },
        });
    };
    openEnvironmentReport(h.studio, runId);
    const section = dialog().getByRole("region", {
        name: "Cost per correct, on-time result",
    });
    await expect.element(section.getByText("50% lower")).toBeVisible();
    await expect
        .element(section.getByText("3 / 5 correct on time"))
        .toBeVisible();
    await section.getByText(/1 previously on-time pass lost/).click();
    await expect.element(section.getByText(/Round 1 · late/)).toBeVisible();
    await section
        .getByRole("combobox", { name: "Cost basis" })
        .selectOptions("recorded");
    expect(section.element().textContent).toContain("Cost unknown");
    expect(section.element().textContent).not.toContain("50% lower");
    expect(reads).toHaveLength(1);
    await section
        .getByRole("combobox", { name: "Current model" })
        .selectOptions("candidate");
    await section.getByLabelText("Time per task (ms)").fill("1200");
    await expect
        .element(section.getByText("Export results"))
        .not.toBeInTheDocument();
    await section.getByRole("button", { name: "Recalculate" }).click();
    await expect
        .element(section.getByText(/Exploring a different limit/))
        .toBeVisible();
    await section.getByRole("button", { name: "Export results" }).click();
    expect(h.downloads[0].filename).toEqual(`task-economics-${runId}.json`);
    expect(reads).toEqual([
        reportPath(runId) + "/task-economics?deadline_ms=2000&baseline=current",
        reportPath(runId) +
            "/task-economics?deadline_ms=1200&baseline=candidate",
    ]);
    expect(writes(h)).toEqual([]);
});

it("requires a new budget review to resume the same interrupted comparison", async () => {
    const { h } = await setup();
    const spec = {
        split: "test",
        protocol: "direct_answer",
        models: ["baseline"],
        max_cases: "all" as const,
    };
    const original = {
        ...report("completed", 2),
        id: runId,
        status: "interrupted",
        plan: plan({ spec }),
        continuation_available: true,
        execution: { state: "interrupted" },
    };
    h.route = async (path) => {
        if (path === reportPath(runId)) return h.response(200, original);
        if (path === "/v1/environments/env/benchmark-plan")
            return h.response(
                200,
                plan({
                    spec: { ...spec, resume_run_id: runId },
                    worker: acceptingWorker(),
                    test_used: true,
                    maximum_model_requests: 1,
                    resume: {
                        run_id: runId,
                        previous_requests: 2,
                        remaining_by_model: { baseline: 1 },
                        remaining_requests: 1,
                        unresolved_cases: 1,
                    },
                }),
            );
        return h.normal(path);
    };
    openEnvironmentReport(h.studio, runId);
    await dialog()
        .getByRole("button", { name: "Review remaining tasks" })
        .click();
    await expect
        .element(dialog().getByText("Continue this comparison"))
        .toBeVisible();
    expect(h.studio.environmentPreview?.runId).toBe(runId);
    const approve = dialog().getByRole("checkbox", { name: /I approve/ });
    await expect.element(approve).not.toBeChecked();
    expect(writes(h).map((c) => c.path)).toEqual([
        "/v1/environments/env/benchmark-plan",
    ]);
    expect(JSON.parse(String(writes(h)[0].options.body))).toMatchObject({
        resume_run_id: runId,
        ...spec,
    });
    await approve.click();
    await dialog().getByRole("button", { name: "Resume comparison" }).click();
    await vi.waitFor(() => expect(writes(h)).toHaveLength(2));
    expect(writes(h)[1].path).toBe("/v1/environments/env/runs");
    expect(
        new Headers(writes(h)[1].options.headers).get("Idempotency-Key"),
    ).toBe(runId);
});

it("previews a versioned scorecard without running inference, saves once and opens the changed request", async () => {
    const { h } = await setup();
    const original = report("completed", 3, {
        plan: plan({
            capture_contracts: {
                baseline: { mode: "content", fields: ["output"] },
            },
            spec: {
                models: ["baseline"],
                protocol: "direct_answer",
                split: "dev",
            },
        }),
    });
    const score = {
        run_id: runId,
        grader: "label-v1",
        approval_digest: "a".repeat(64),
        model_requests_made: 0,
        rows: [{ model: "baseline", before: 1, after: 2, graded: 2 }],
        graded: 2,
        excluded: { unavailable: 1 },
        changes: [
            {
                request_id: "receipt",
                model: "baseline",
                task_id: "task3",
                reason: "case",
                repetition: 1,
                before: false,
                after: true,
            },
        ],
    };
    h.route = async (path) => {
        if (path === reportPath(runId)) return h.response(200, original);
        if (path === reportPath(runId) + "/regrades?grader=label-v1")
            return h.response(200, { ...score, history: [] });
        if (path === reportPath(runId) + "/regrades")
            return h.response(200, {
                ...score,
                history: [{ ...score, saved_at: "2026-12-18T11:00:00Z" }],
            });
        return h.normal(path);
    };
    openEnvironmentReport(h.studio, runId);
    await dialog()
        .getByText(/Regrade saved answers/)
        .click();
    await dialog().getByRole("button", { name: "Preview scores" }).click();
    await expect
        .element(dialog().getByText(/1 answer unavailable/))
        .toBeVisible();
    await expect.element(dialog().getByText(/1 changed score/)).toBeVisible();
    expect(writes(h)).toEqual([]);
    await dialog().getByRole("button", { name: "Save scorecard" }).click();
    await expect.element(dialog().getByText("Scorecard saved")).toBeVisible();
    expect(writes(h).map((c) => c.path)).toEqual([
        reportPath(runId) + "/regrades",
    ]);
    expect(JSON.parse(String(writes(h)[0].options.body))).toEqual({
        grader: score.grader,
        approval_digest: score.approval_digest,
        approved: true,
    });
    await dialog()
        .getByText(/1 changed score/)
        .first()
        .click();
    await expect
        .element(dialog().getByText("Capitalization").first())
        .toBeVisible();
    await dialog()
        .getByRole("button", { name: /Missed → Passed/ })
        .first()
        .click();
    expect(h.studio.detail?.params?.request).toBe("receipt");
    expect(writes(h)).toHaveLength(1);
});

it("requires a separate quote for provider timeouts and preserves the existing comparison", async () => {
    const { h } = await setup();
    const spec = {
        models: ["baseline"],
        protocol: "direct_answer",
        split: "dev",
    };
    const original = report("completed", 97, {
        retryable_timeouts: 3,
        plan: plan({ spec }),
    });
    h.route = async (path) => {
        if (path === reportPath(runId)) return h.response(200, original);
        if (path === "/v1/environments/env/benchmark-plan")
            return h.response(
                200,
                plan({
                    spec: {
                        ...spec,
                        resume_run_id: runId,
                        retry_timeouts: true,
                    },
                    budgets: {
                        synthetic: { reserved_usd: "0.03", available_usd: "5" },
                    },
                    maximum_model_requests: 3,
                    resume: {
                        retry_timeouts: true,
                        run_id: runId,
                        remaining_requests: 3,
                        remaining_by_model: { baseline: 3 },
                        previous_requests: 100,
                        unresolved_cases: 0,
                    },
                }),
            );
        return h.normal(path);
    };
    openEnvironmentReport(h.studio, runId);
    await dialog().getByRole("button", { name: "Review 3 timeouts" }).click();
    await expect
        .element(dialog().getByText("Retry only timed-out requests"))
        .toBeVisible();
    await expect
        .element(dialog().getByText(/provider may charge for both attempts/))
        .toBeVisible();
    expect(writes(h)).toHaveLength(1);
    expect(JSON.parse(String(writes(h)[0].options.body))).toMatchObject({
        resume_run_id: runId,
        retry_timeouts: true,
    });
    const retry = dialog().getByRole("button", { name: "Retry timeouts" });
    await expect.element(retry).toBeDisabled();
    await dialog()
        .getByRole("checkbox", { name: /I approve/ })
        .click();
    await retry.click();
    await vi.waitFor(() => expect(writes(h)).toHaveLength(2));
    expect(JSON.parse(String(writes(h)[1].options.body))).toMatchObject({
        resume_run_id: runId,
        retry_timeouts: true,
        approved: true,
    });
    expect(
        new Headers(writes(h)[1].options.headers).get("Idempotency-Key"),
    ).toBe(runId);
});

it.each([0, 3])(
    "shows only the %i common trials up front when two models are missing different answers",
    async (shared) => {
        const { h } = await setup();
        const capture = { mode: "content", fields: ["output"] };
        const original = report("completed", 10, {
            plan: plan({
                capture_contracts: { baseline: capture, candidate: capture },
                spec: {
                    models: ["baseline", "candidate"],
                    protocol: "direct_answer",
                    split: "dev",
                },
            }),
        });
        const score = {
            run_id: runId,
            grader: "label-v1",
            approval_digest: "b".repeat(64),
            model_requests_made: 0,
            rows: [
                { model: "baseline", before: 1, after: 2, graded: 4 },
                { model: "candidate", before: 1, after: 1, graded: 4 },
            ],
            matched_rows: [
                { model: "baseline", before: 0, after: 0, graded: shared },
                { model: "candidate", before: 0, after: 0, graded: shared },
            ],
            graded: 8,
            excluded: { unavailable: 2 },
            changes: [],
            history: [],
        };
        h.route = async (path) => {
            if (path === reportPath(runId)) return h.response(200, original);
            if (path === reportPath(runId) + "/regrades?grader=label-v1")
                return h.response(200, score);
            return h.normal(path);
        };
        openEnvironmentReport(h.studio, runId);
        await dialog()
            .getByText(/Regrade saved answers/)
            .click();
        await dialog().getByRole("button", { name: "Preview scores" }).click();
        if (shared) {
            await expect
                .element(
                    dialog().getByText(
                        /Same tasks and trials across all models/,
                    ),
                )
                .toBeVisible();
            await expect
                .element(
                    dialog()
                        .getByRole("group", { name: /Now passed 0 of 3/ })
                        .first(),
                )
                .toBeVisible();
        } else {
            await expect
                .element(dialog().getByText(/No shared trials/))
                .toBeVisible();
        }
        const extra = dialog()
            .getByRole("group", {
                name: /Now passed 2 of 4/,
                includeHidden: true,
            })
            .first();
        await expect.element(extra).not.toBeVisible();
        await dialog().getByText("All eligible answers by model").click();
        await expect.element(extra).toBeVisible();
        expect(writes(h)).toEqual([]);
    },
);

it("explains the cost of changing graders before starting a mixed comparison", async () => {
    const { h } = await setup();
    showEnvironmentPreview(
        h.studio,
        "env",
        plan({
            spec: {
                models: ["baseline", "candidate"],
                split: "dev",
                protocol: "direct_answer",
            },
            capture_contracts: {
                baseline: { mode: "off", fields: [] },
                candidate: {
                    mode: "content",
                    fields: ["output"],
                    retention_days: 7,
                },
            },
            regrade_capture: {
                baseline: "capture_off",
                candidate: "output_requested",
            },
        }),
    );
    await expect
        .element(dialog().getByText("Scores only", { exact: true }))
        .toBeVisible();
    await expect
        .element(dialog().getByText("Output requested", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            dialog().getByText(/will need a new run if you change the grader/),
        )
        .toBeVisible();
    expect(writes(h)).toEqual([]);
});

it("explains why old scores cannot be regraded without running anything", async () => {
    const { h } = await setup();
    const original = report("completed", 3, {
        plan: plan({
            spec: {
                models: ["baseline"],
                protocol: "direct_answer",
                split: "dev",
            },
            capture_contracts: { baseline: { mode: "off", fields: [] } },
        }),
    });
    h.route = async (path) =>
        path === reportPath(runId) ? h.response(200, original) : h.normal(path);
    openEnvironmentReport(h.studio, runId);
    await expect
        .element(
            dialog().getByText(/Capture was off. This run saved scores only/),
        )
        .toBeVisible();
    expect(h.calls.some((c) => c.path.includes("/regrades"))).toBe(false);
    expect(writes(h)).toEqual([]);
});

const reviewed = (names = ["baseline", "candidate"]) =>
    report("completed", 6, {
        plan: plan({
            capture_contracts: Object.fromEntries(
                names.map((name) => [
                    name,
                    { mode: "content", fields: ["output"] },
                ]),
            ),
            spec: { models: names, protocol: "direct_answer", split: "dev" },
        }),
    });
const baseCard = {
    run_id: runId,
    total: 1,
    reviewed: 0,
    excluded: 1,
    model_requests_made: 0,
};
const firstPair = {
    ...baseCard,
    pair: {
        id: "1".repeat(32),
        prompt: "A customer needs help",
        a: "I can help",
        b: "Please wait",
    },
};
const reviewButton = (name: string) =>
    dialog().getByRole("button", { name, exact: true });

it("opens a blind dataset comparison without exposing scores or sending new model calls", async () => {
    const { h } = await setup();
    const original = reviewed();
    original.plan!.spec!.blind_review = true;
    const url = reportPath(runId) + "/reply-review";
    h.route = async (path) => {
        if (path === reportPath(runId)) return h.response(200, original);
        if (path === url) return h.response(200, { ...baseCard, total: 0 });
        return h.normal(path);
    };
    openEnvironmentReport(h.studio, runId);
    await expect.element(reviewButton("Review replies")).toBeVisible();
    expect(reviewButton("Download report").query()).toBeNull();
    expect(dialog().element().textContent).not.toMatch(/baseline|candidate/);
    expect(writes(h)).toEqual([]);
    await reviewButton("Review replies").click();
    await expect
        .element(dialog().getByText("No matching replies left"))
        .toBeVisible();
    await reviewButton("Open report").click();
    await expect.element(reviewButton("Download report")).toBeVisible();
    expect(writes(h).map((c) => c.path)).toEqual([url]);
});

it("keeps model names hidden until voting and sends only the vote and pair reference", async () => {
    const { h } = await setup();
    const original = reviewed();
    const url = reportPath(runId) + "/reply-review";
    const model = {
        wins: 0,
        accepted: 0,
        recorded_usd: null,
        usd_per_accepted: null,
        p50_ms: 75,
        p95_ms: 126,
    };
    const revision = "Please let me check that for you.";
    h.route = async (path, options) => {
        if (path === reportPath(runId)) return h.response(200, original);
        if (path === url) {
            const payload = JSON.parse(String(options.body));
            return h.response(
                200,
                payload.vote
                    ? {
                          ...baseCard,
                          reviewed: 1,
                          summary: {
                              models: [
                                  { ...model, model: "baseline" },
                                  { ...model, model: "candidate" },
                              ],
                              ties: 0,
                              neither: 1,
                              revisions: [
                                  {
                                      task_id: "task",
                                      request: firstPair.pair.prompt,
                                      repetition: 1,
                                      revision,
                                  },
                              ],
                              agreement: { matches: 1, comparisons: 2 },
                          },
                      }
                    : firstPair,
            );
        }
        return h.normal(path);
    };
    openEnvironmentReport(h.studio, runId);
    await reviewButton("Review replies").click();
    await expect.element(dialog().getByText("I can help")).toBeVisible();
    await expect.element(dialog()).not.toHaveTextContent(/baseline|candidate/);
    await expect.element(reviewButton("Save and see results")).toBeDisabled();
    await reviewButton("Neither works").click();
    await dialog().getByRole("textbox").fill(revision);
    await reviewButton("Save and see results").click();
    await expect
        .element(dialog().getByText(/1 of 2 overlapping votes/))
        .toBeVisible();
    await expect.element(dialog().getByText("baseline")).toBeVisible();
    await dialog()
        .getByText(/Your suggested replies/)
        .click();
    await expect.element(dialog().getByText(revision)).toBeVisible();
    expect(writes(h).map((c) => c.path)).toEqual([url, url]);
    expect(writes(h).map((c) => JSON.parse(String(c.options.body)))).toEqual([
        { models: ["baseline", "candidate"] },
        {
            models: ["baseline", "candidate"],
            vote: { id: firstPair.pair.id, choice: "neither", revision },
        },
    ]);
});

it("rates criteria independently, clears them between pairs and reveals counts at the end", async () => {
    const { h } = await setup();
    const url = reportPath(runId) + "/reply-review";
    const score = (model: string, met: number) => ({
        model,
        accepted: 2,
        wins: 0,
        recorded_usd: null,
        usd_per_accepted: null,
        p50_ms: null,
        p95_ms: null,
        criteria: { grounding: { met, rated: 1 } },
    });
    let reviewedCount = 0;
    let conflicts: number | undefined = 2;
    h.route = async (path, options) => {
        if (path === reportPath(runId)) return h.response(200, reviewed());
        if (path !== url) return h.normal(path);
        if (JSON.parse(String(options.body)).vote) reviewedCount++;
        const card = { ...baseCard, total: 2, reviewed: reviewedCount };
        if (reviewedCount < 2)
            return h.response(200, {
                ...card,
                pair: {
                    ...firstPair.pair,
                    id: String(reviewedCount + 1).repeat(32),
                },
            });
        return h.response(200, {
            ...card,
            summary: {
                models: [score("baseline", 1), score("candidate", 0)],
                ties: 2,
                exact_match_conflicts: conflicts,
                neither: 0,
                revisions: [],
                agreement: { matches: 0, comparisons: 0 },
            },
        });
    };
    openEnvironmentReport(h.studio, runId);
    await reviewButton("Review replies").click();
    await dialog()
        .getByText(/Review checklist/)
        .click();
    const fact = dialog().getByRole("group", { name: "Sticks to the facts" });
    const a = fact.getByRole("button", { name: "A", exact: true });
    const both = fact.getByRole("button", { name: "Both" });
    await both.click();
    await both.click();
    await expect.element(both).toHaveAttribute("aria-pressed", "false");
    await a.click();
    await expect.element(reviewButton("Save and next")).toBeDisabled();
    await reviewButton("Both work").click();
    await reviewButton("Save and next").click();
    await expect.element(dialog().getByText("Reply pair 2 of 2")).toBeVisible();
    await expect.element(a).toHaveAttribute("aria-pressed", "false");
    await expect.element(dialog()).not.toHaveTextContent(/baseline|candidate/);
    await reviewButton("Both work").click();
    await reviewButton("Save and see results").click();
    await expect
        .element(dialog().getByText("1 / 1", { exact: true }))
        .toBeVisible();
    await expect
        .element(dialog().getByText("0 / 1", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            dialog().getByText(
                "You accepted both replies in 2 pairs with different text.",
            ),
        )
        .toBeVisible();
    expect(
        writes(h).map((c) => JSON.parse(String(c.options.body)).vote),
    ).toEqual([
        undefined,
        { id: firstPair.pair.id, choice: "tie", criteria: { grounding: "a" } },
        { id: "2".repeat(32), choice: "tie" },
    ]);
    // An older operator can omit the count. Only a measured zero confirms a match.
    conflicts = 0;
    await reviewButton("Refresh results").click();
    const matched = dialog().getByText(/The replies matched exactly/);
    await expect.element(matched).toBeVisible();
    conflicts = undefined;
    await reviewButton("Refresh results").click();
    await expect.element(matched).not.toBeInTheDocument();
    await expect
        .element(dialog())
        .not.toHaveTextContent(/exact-match reference/);
});

it("opens an exact missed reply, pages without voting and forgets it on withdrawal", async () => {
    const { h } = await setup();
    const url = reportPath(runId) + "/reply-review";
    const digest = "f".repeat(64);
    const common = {
        wins: 0,
        recorded_usd: null,
        usd_per_accepted: null,
        p50_ms: null,
        p95_ms: null,
    };
    const card = {
        ...baseCard,
        total: 2,
        reviewed: 2,
        review_digest: digest,
        summary: {
            models: [
                {
                    ...common,
                    model: "baseline",
                    accepted: 2,
                    criteria: { tone: { met: 1, rated: 2 } },
                },
                {
                    ...common,
                    model: "candidate",
                    accepted: 0,
                    criteria: { tone: { met: 2, rated: 2 } },
                },
            ],
            ties: 0,
            neither: 0,
            revisions: [],
            agreement: { matches: 0, comparisons: 0 },
        },
    };
    let withdrawn = false;
    h.route = async (path, options) => {
        if (path === reportPath(runId)) return h.response(200, reviewed());
        if (path !== url) return h.normal(path);
        const query = JSON.parse(String(options.body)).inspect_miss;
        if (withdrawn) return h.response(409, { detail: "gone" });
        if (!query) return h.response(200, card);
        const accepted = query.model === "baseline";
        return h.response(200, {
            ...card,
            miss: {
                model: query.model,
                criterion: query.criterion,
                index: query.index,
                total: accepted ? 1 : 2,
                task_id: "task",
                repetition: query.index + 1,
                prompt: "When will this ship?",
                observations: [{ tool: "shipping", result: "Packed today." }],
                reply: query.index ? "Check later." : "Call us tomorrow.",
                accepted,
                criteria: { tone: !accepted },
                revision: null,
            },
        });
    };
    openEnvironmentReport(h.studio, runId);
    await reviewButton("Review replies").click();
    await expect
        .element(reviewButton("Review declined replies for baseline"))
        .not.toBeInTheDocument();
    await reviewButton(
        "Review misses for baseline · Uses the right tone · 1 of 2 met",
    ).click();
    await expect
        .element(dialog().getByText("Reply · Accepted overall"))
        .toBeVisible();
    await expect.element(dialog().getByText("Packed today.")).toBeVisible();
    await expect.element(reviewButton("Next reply")).not.toBeInTheDocument();
    await reviewButton("Back to results").click();
    await reviewButton("Review declined replies for candidate").click();
    await expect.element(reviewButton("Previous reply")).toBeDisabled();
    await reviewButton("Next reply").click();
    await expect.element(dialog().getByText("Check later.")).toBeVisible();
    await expect.element(reviewButton("Next reply")).toBeDisabled();
    withdrawn = true;
    await reviewButton("Previous reply").click();
    await expect.element(reviewButton("Resume review")).toBeVisible();
    await expect
        .element(dialog())
        .not.toHaveTextContent(/Check later|Packed today|Call us tomorrow/);
    const inspect = (
        model: string,
        criterion: string | null,
        index: number,
    ) => ({ model, criterion, index, review_digest: digest });
    expect(writes(h).map((c) => JSON.parse(String(c.options.body)))).toEqual(
        [
            undefined,
            inspect("baseline", "tone", 0),
            undefined,
            inspect("candidate", null, 0),
            inspect("candidate", null, 1),
            inspect("candidate", null, 0),
        ].map((filter) => ({
            models: ["baseline", "candidate"],
            ...(filter ? { inspect_miss: filter } : {}),
        })),
    );
});

it("keeps an invalid suggestion editable without advancing to another pair", async () => {
    const { h } = await setup();
    const original = reviewed();
    h.route = async (path, options) => {
        if (path === reportPath(runId)) return h.response(200, original);
        if (path.endsWith("/reply-review"))
            return JSON.parse(String(options.body)).vote
                ? h.response(422, { detail: "Choose different wording." })
                : h.response(200, firstPair);
        return h.normal(path);
    };
    openEnvironmentReport(h.studio, runId);
    await reviewButton("Review replies").click();
    await reviewButton("Neither works").click();
    await dialog().getByRole("textbox").fill(firstPair.pair.a);
    await reviewButton("Save and see results").click();
    await expect
        .element(dialog().getByText(/Use your own wording/))
        .toBeVisible();
    await expect
        .element(dialog().getByRole("textbox"))
        .toHaveValue(firstPair.pair.a);
    await expect.element(reviewButton("Save and see results")).toBeEnabled();
    expect(writes(h)).toHaveLength(2);
});

it("chooses a pair from larger runs and clears an expired reply before retry", async () => {
    const { h } = await setup();
    const original = reviewed(["baseline", "candidate", "third"]);
    let calls = 0;
    h.route = async (path) => {
        if (path === reportPath(runId)) return h.response(200, original);
        if (path.endsWith("/reply-review")) {
            calls++;
            if (calls === 1)
                return h.response(200, {
                    ...firstPair,
                    pair: { ...firstPair.pair, b: firstPair.pair.a },
                });
            if (calls === 2) return h.response(409, { detail: "Unavailable" });
            return h.response(200, { ...baseCard, total: 0 });
        }
        return h.normal(path);
    };
    openEnvironmentReport(h.studio, runId);
    await reviewButton("Review replies").click();
    await expect.element(reviewButton("candidate vs third")).toBeVisible();
    expect(calls).toBe(0);
    await reviewButton("candidate vs third").click();
    await expect.element(dialog().getByText(/The replies match/)).toBeVisible();
    await expect.element(reviewButton("Prefer A")).not.toBeInTheDocument();
    await dialog()
        .getByText(/Review checklist/)
        .click();
    const tone = dialog().getByRole("group", { name: "Uses the right tone" });
    await expect
        .element(tone.getByRole("button", { name: "A", exact: true }))
        .not.toBeInTheDocument();
    await expect
        .element(tone.getByRole("button", { name: "Both" }))
        .toBeVisible();
    await reviewButton("Both work").click();
    await reviewButton("Save and see results").click();
    await expect.element(reviewButton("Resume review")).toBeVisible();
    await expect.element(dialog()).not.toHaveTextContent(/I can help/);
    await reviewButton("Resume review").click();
    await expect
        .element(dialog().getByText("No matching replies left"))
        .toBeVisible();
    expect(writes(h).map((c) => JSON.parse(String(c.options.body)))).toEqual([
        { models: ["candidate", "third"] },
        {
            models: ["candidate", "third"],
            vote: { id: firstPair.pair.id, choice: "tie" },
        },
        { models: ["candidate", "third"] },
    ]);
});

it("shows recorded results as plain text before the two anonymous replies", async () => {
    const { h } = await setup();
    const original = reviewed();
    const observations = [
        { tool: "warehouse.check", result: '{"status":"packed"}' },
        { tool: "shipment.date", result: "<strong>Friday</strong>" },
    ];
    h.route = async (path) => {
        if (path === reportPath(runId)) return h.response(200, original);
        if (path.endsWith("/reply-review"))
            return h.response(200, {
                ...firstPair,
                pair: { ...firstPair.pair, observations },
            });
        return h.normal(path);
    };
    openEnvironmentReport(h.studio, runId);
    await reviewButton("Review replies").click();
    await expect
        .element(dialog().getByText("Recorded tool results"))
        .toBeVisible();
    await expect
        .element(dialog().getByText("1. warehouse.check"))
        .toBeVisible();
    await expect
        .element(dialog().getByText(observations[1].result))
        .toBeVisible();
    await expect.element(dialog().getByText(firstPair.pair.a)).toBeVisible();
    expect(writes(h)).toHaveLength(1);
});
