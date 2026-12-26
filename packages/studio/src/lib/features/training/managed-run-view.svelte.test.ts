import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { render } from "vitest-browser-svelte";
import { trainedModel } from "#lib/features/models/testing/fixtures.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    type Harness,
} from "#lib/test/studio-harness.ts";
import ManagedRunView from "./managed-run-view.svelte";
import { openManagedRun } from "./open.ts";
import {
    managedRun,
    runId,
    sagemakerCatalog,
    servableRun,
    writesOf,
} from "./testing/fixtures.ts";
import type { CheckedManagedRun } from "./types.ts";

beforeEach(() => {
    gotoCalls.length = 0;
});

afterEach(() => {
    vi.unstubAllGlobals();
});

const sessionId = "b".repeat(32);

/** Opens the run's detail and renders its view, which reads `runs[id]` on each request. */
async function show(
    h: Harness,
    id: string,
    runs: Record<string, CheckedManagedRun>,
    route?: (
        url: string,
        options: RequestInit,
    ) => Promise<Response> | undefined,
) {
    h.route = async (url, options) => {
        const answer = route?.(url, options);
        if (answer) return answer;
        const run = url.match(
            /^\/v1\/managed-runs\/([0-9a-f]{32})\?include_cases=true$/,
        )?.[1];
        if (run && runs[run]) return h.response(200, runs[run]);
        return h.normal(url);
    };
    openManagedRun(h.studio, { id });
    const view = await render(ManagedRunView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });
    return view;
}

it.each([
    [
        "Evaluation passed. Saved without serving.",
        "Evaluation passed. The GPU stopped without serving requests.",
    ],
    ["Serving request limit reached", "The GPU stopped at the request limit."],
    ["Idle limit reached", "The GPU stopped at the idle limit."],
])(
    "reports a normal stop once without an error alert for %s",
    async (reason, sentence) => {
        const h = connectHarness(createHarness());
        const run = servableRun();
        run.progress = { ...run.progress, reason };
        if (reason.startsWith("Evaluation")) {
            run.serving_from = sessionId;
            run.evaluation_only = "checkpoint";
        }
        const view = await show(h, runId, { [runId]: run });
        await expect.element(view.getByText(sentence)).toBeVisible();
        await expect.element(view.getByText(reason)).not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it("preserves an unexpected failure after the GPU stops", async () => {
    const h = connectHarness(createHarness());
    const run = servableRun();
    run.progress = { ...run.progress, reason: "Missed scheduled start" };
    const view = await show(h, runId, { [runId]: run });
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent("Missed scheduled start");
});

function capacityFailure() {
    const run = managedRun("failed");
    run.progress = {
        provider_status: "capacity_unavailable",
        reason: "No GPUs available. Try again.",
        training: { steps: 64 },
        artifact: { kind: "causal-lm" },
    };
    return run;
}

function independentCheck(passed: boolean) {
    return {
        state: "graded" as const,
        parent_run_id: runId,
        evaluation_run_id: sessionId,
        recheck_score: {
            run_id: sessionId,
            gate_passed: passed,
            passed: passed ? 14 : 9,
            total: 14,
            max_tokens: 32,
        },
    };
}

it.each([true, false])(
    "opens a separate graded recheck on the original run, passed=%s",
    async (passed) => {
        const h = connectHarness(createHarness());
        const parent = capacityFailure();
        parent.checkpoint_recovery = independentCheck(passed);
        parent.progress.capacity_retry = { run_id: sessionId };
        const view = await show(h, runId, { [runId]: parent });
        await expect
            .element(
                view.getByText(
                    passed
                        ? "Recheck · 14 / 14 · Gate passed"
                        : "Recheck · 9 / 14 · Gate failed",
                ),
            )
            .toBeVisible();
        await expect
            .element(view.getByText("32 output tokens max"))
            .toBeVisible();
        await expect.element(view.getByText("Original test")).toBeVisible();
        await expect.element(view.getByText("Not run")).toBeVisible();
        await expect
            .element(view.getByText("No GPUs available. Try again."))
            .not.toBeInTheDocument();
        await expect
            .element(
                view.getByRole("button", {
                    name: /Open retry session|Start inference|Try model/,
                }),
            )
            .not.toBeInTheDocument();
        await view.getByRole("button", { name: "View recheck" }).click();
        expect(h.studio.detail?.key).toBe("managed-run:" + sessionId);
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it.each([
    ["review_evaluation", 0, "Check evaluation cost"],
    ["review_retry", 4, "Review GPU retry"],
] as const)(
    "takes %s to the exact saved model without submitting a job",
    async (state, requests, name) => {
        const h = connectHarness(createHarness());
        h.studio.workspace!.workspace_role = "operator";
        const run = capacityFailure();
        run.request.serving_requests = requests;
        run.checkpoint_recovery = { state, parent_run_id: runId };
        const view = await show(h, runId, { [runId]: run });
        await expect
            .element(view.getByText(/Training saved the weights/))
            .toBeVisible();
        await view.getByRole("button", { name }).click();
        expect(h.studio.detail?.key).toBe("trained-model:" + runId);
        expect(h.studio.detail?.params?.section).toBe(
            requests === 0 ? "evaluation-cost" : undefined,
        );
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it("drops a recovered grade when the same parent revision loses source access", async () => {
    const h = connectHarness(createHarness());
    const run = capacityFailure();
    run.checkpoint_recovery = independentCheck(true);
    const responses = { [runId]: run };
    const view = await show(h, runId, responses);
    const link = view.getByRole("button", { name: "View recheck" });
    await expect.element(link).toBeVisible();
    responses[runId] = capacityFailure();
    await expect.poll(() => h.readTimers().length).toBe(1);
    expect(await h.tick()).toBe(3000);
    await expect.element(link).not.toBeInTheDocument();
    await expect
        .element(view.getByText("No GPUs available. Try again."))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("hides a detached recheck instead of applying it to the original run", async () => {
    const h = connectHarness(createHarness());
    const run = capacityFailure();
    run.checkpoint_recovery = {
        ...independentCheck(true),
        evaluation_run_id: runId,
    };
    const view = await show(h, runId, { [runId]: run });
    await expect
        .element(view.getByText("No GPUs available. Try again."))
        .toBeVisible();
    await expect
        .element(view.getByRole("button", { name: "View recheck" }))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("opens the funded retry from a failed parent without resubmitting", async () => {
    const h = connectHarness(createHarness());
    const parent = managedRun("failed");
    parent.progress = {
        reason: "No GPUs available. Try again.",
        capacity_retry: { run_id: sessionId },
    };
    const view = await show(h, runId, {
        [runId]: parent,
        [sessionId]: {
            ...managedRun("queued"),
            id: sessionId,
            serving_from: runId,
        },
    });
    await expect
        .element(view.getByText(/No GPUs available. Try again/))
        .not.toBeInTheDocument();
    await expect.element(view.getByText("GPU unavailable")).toBeVisible();
    await view.getByRole("button", { name: "Open retry session" }).click();
    expect(h.studio.detail?.key).toBe("managed-run:" + sessionId);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("rechecks the budget without starting a stopped model", async () => {
    const h = connectHarness(createHarness());
    const saved = servableRun();
    h.studio.managed.catalog = sagemakerCatalog({
        inference_budget_unavailable: true,
    });
    const view = await show(h, runId, { [runId]: saved }, (path) => {
        if (path === "/v1/managed-runs/catalog")
            return Promise.resolve(h.response(200, sagemakerCatalog()));
        if (path === "/v1/managed-runs")
            return Promise.resolve(h.response(200, { items: [saved] }));
    });
    const start = view.getByRole("button", { name: "Start inference" });
    await expect.element(start).not.toBeInTheDocument();
    await view.getByRole("button", { name: "Recheck budget" }).click();
    await expect.element(start).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    expect(h.calls.some((call) => call.path.includes("/serve"))).toBe(false);
});

it("shows a blocked request budget while keeping the exact run available to stop", async () => {
    const h = connectHarness(createHarness());
    const run = {
        ...managedRun("serving"),
        progress: { lease_expires_at: Date.now() / 1000 + 600 },
        request_state: "budget_unavailable",
    };
    const view = await show(h, runId, { [runId]: run });
    const status = view.getByRole("region", { name: "Status" });
    await expect.element(status.getByText("Budget unavailable")).toBeVisible();
    await expect.element(view.getByText(/^Serving ends /)).toBeVisible();
    await expect
        .element(status.getByText(/Compute charges may continue/))
        .toBeVisible();
    await expect
        .element(status.getByRole("button", { name: "Try model" }))
        .not.toBeInTheDocument();
    await expect
        .element(status.getByRole("button", { name: "Stop run" }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("lets viewers check a session without offering to stop the run", async () => {
    const h = connectHarness(createHarness());
    h.studio.workspace!.workspace_role = "viewer";
    const view = await show(h, runId, { [runId]: managedRun("serving") });
    await expect
        .element(view.getByRole("button", { name: "Activity" }))
        .toBeVisible();
    await expect
        .element(view.getByRole("button", { name: "Stop run" }))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("lets operators inspect synthetic misses separately from broken replies without rerunning", async () => {
    const h = connectHarness(createHarness());
    const run = managedRun("evaluation_failed");
    run.progress.evaluation = {
        passed: 3,
        total: 6,
        score: 0.5,
        errors: 1,
        min_score: 0.9,
        metric: "exact_match",
        gate_passed: false,
        synthetic_test_rows: { incorrect: [1, 5], errors: [4] },
    };
    const view = await show(h, runId, { [runId]: run });
    await view.getByText("Review failed synthetic cases (3)").click();
    const panel = view.getByRole("region", { name: "Evaluation" });
    await expect.element(panel.getByText("Wrong answers (2)")).toBeVisible();
    await expect
        .element(panel.getByText("1, 5", { exact: true }))
        .toBeVisible();
    await expect
        .element(panel.getByText("Request or response errors (1)"))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("opens a run's export without starting compute and never treats a serving session as a new model", async () => {
    const h = connectHarness(createHarness());
    const run = servableRun();
    const view = await show(h, runId, { [runId]: run });
    await view.getByRole("button", { name: "View saved model" }).click();
    expect(h.studio.detail?.key).toBe("trained-model:" + runId);
    expect(writesOf(h.calls)).toHaveLength(0);
    view.unmount();
    const session = { ...run, id: sessionId, serving_from: runId };
    const sessionView = await show(h, sessionId, { [sessionId]: session });
    await expect
        .element(sessionView.getByRole("button", { name: "Activity" }))
        .toBeVisible();
    await expect
        .element(sessionView.getByRole("button", { name: "View saved model" }))
        .not.toBeInTheDocument();
});

it("renders untrusted names as text, the compute details and a stop that cannot be repeated", async () => {
    const h = connectHarness(createHarness());
    const run: CheckedManagedRun = {
        ...managedRun("training"),
        request: {
            name: "<img src=x onerror=alert(1)>",
            model: '"<script>',
            recipe: { method: "sft" },
            serving_requests: 100,
        },
        compute: [
            {
                stage: "training",
                reserved_usd: "1.5",
                held_usd: "1.5",
                recorded_charge_usd: null,
            },
        ] as never,
        compute_estimates: {
            training: {
                instance: "ml.g5.xlarge",
                hourly_usd: "1.408",
                estimated_usd: "0.140800",
            },
        } as never,
    };
    const stopped = { ...run, stop_requested: true };
    const view = await show(h, runId, { [runId]: run }, (url) =>
        url === `/v1/managed-runs/${runId}/stop`
            ? Promise.resolve(h.response(200, stopped))
            : undefined,
    );

    await expect
        .element(view.getByRole("region", { name: "Status" }))
        .toBeVisible();
    await expect
        .poll(() => h.studio.detail?.title)
        .toBe("<img src=x onerror=alert(1)>");
    expect(view.container.querySelector("img, script")).toBe(null);
    await expect
        .element(view.getByRole("list", { name: "Stages" }))
        .toHaveTextContent(/Awaiting result/);

    await view
        .getByRole("button", { name: "Compute and request details" })
        .click();
    await expect
        .element(
            view.getByText("training · ml.g5.xlarge · $1.408/h · $0.1408 est."),
        )
        .toBeVisible();
    await expect
        .element(
            view.getByText("Serving includes startup through cleanup", {
                exact: false,
            }),
        )
        .toBeVisible();
    await expect
        .element(view.getByRole("table", { name: "Compute charges" }))
        .toHaveTextContent(
            "Held Recorded charge training $1.5 $1.5 Unrecorded",
        );

    await view.getByRole("button", { name: "Stop run" }).click();
    await expect
        .element(view.getByRole("button", { name: "Stopping…" }))
        .toBeDisabled();
    expect(writesOf(h.calls).map((c) => c.path)).toEqual([
        `/v1/managed-runs/${runId}/stop`,
    ]);
});

it("refreshes a newly finished scorer before offering its GRPO policy", async () => {
    const dataset = {
        kind: "datasets",
        name: "tickets",
        id: "d".repeat(64),
        metric: "exact_match",
    };
    const h = connectHarness(createHarness(), {
        artifacts: [dataset] as never,
    });
    const run = managedRun("artifact_ready");
    run.request.recipe.method = "reward";
    const stale = sagemakerCatalog({
        models: [
            { name: "tiny", kind: "causal-lm", methods: ["reward", "grpo"] },
        ],
        reward_models: [],
    });
    h.studio.managed.catalog = stale;
    const catalog = {
        ...stale,
        reward_models: [
            {
                name: "reward-" + runId,
                run_id: runId,
                label: "first-run",
                feedback_origin: "synthetic",
                dataset: dataset.id,
                models: ["tiny"],
            },
        ],
    };
    const view = await show(h, runId, { [runId]: run }, (url) => {
        if (url === "/v1/managed-runs/catalog")
            return Promise.resolve(h.response(200, catalog));
        if (url === "/v1/managed-runs")
            return Promise.resolve(h.response(200, { items: [run] }));
    });
    await view.getByRole("button", { name: "Continue RLHF with GRPO" }).click();
    await vi.waitFor(() =>
        expect(h.studio.form?.state?.values).toMatchObject({
            "recipe.method": "grpo",
            source: dataset.id,
            model: "tiny",
            reward_model: "reward-" + runId,
        }),
    );
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("test_serving_performance_and_warm_session_shortcut_use_real_measurements", async () => {
    const h = connectHarness(createHarness());
    h.studio.managed.catalog = sagemakerCatalog();
    const session: CheckedManagedRun = {
        ...managedRun("serving"),
        id: sessionId,
        serving_from: runId,
        progress: {
            endpoint_startup_ms: 309456,
            endpoint: { max_concurrency: 4 },
            lease_expires_at: Date.now() / 1000 + 600,
            evaluation: {
                worker_metrics: {
                    runtime_load_ms: 15470,
                    weights_load_ms: 3310,
                    peak_allocated_bytes: 1610612736,
                },
            },
        } as never,
    };
    h.studio.managed.items = [session];
    const view = await show(h, runId, {
        [runId]: servableRun(),
        [sessionId]: session,
    });

    const actions = view.getByRole("group", { name: "Run actions" });
    await expect
        .element(actions.getByRole("button", { name: "Try model" }))
        .toBeVisible();
    await expect
        .element(actions.getByRole("button", { name: "View session" }))
        .toBeVisible();
    await expect
        .element(actions.getByRole("button", { name: "Start inference" }))
        .not.toBeInTheDocument();
    await expect
        .element(view.getByRole("list", { name: "Stages" }))
        .toHaveTextContent(/Inference/);

    const listed = () => {
        const item = h.studio.managed.items.find((r) => r.id === sessionId);
        if (!item) throw new Error("The session is not listed");
        return item;
    };
    listed().stop_requested = true;
    await expect
        .element(actions.getByRole("button", { name: "Try model" }))
        .not.toBeInTheDocument();

    // The session's own view shows its measured startup and limits, never raw fields.
    h.studio.closeDetail();
    view.unmount();
    listed().stop_requested = false;
    const live = await show(h, sessionId, {
        [runId]: servableRun(),
        [sessionId]: session,
    });
    const performance = live.getByRole("region", {
        name: "Serving performance",
    });
    for (const value of ["309.46 s", "15.47 s", "3.31 s", "1.50 GiB"])
        await expect.element(performance).toHaveTextContent(value);
    await expect
        .element(performance)
        .toHaveTextContent(/Concurrent request limit\s*4/);
    await expect
        .element(
            performance.getByText(
                "Endpoint startup includes worker initialization and model loading.",
            ),
        )
        .toBeVisible();
    await expect
        .element(live.getByRole("list", { name: "Session timing" }))
        .not.toBeInTheDocument();
    await expect
        .element(live.getByText("GPU startup", { exact: true }))
        .toBeVisible();
    await expect
        .element(live.getByRole("button", { name: "View training run" }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("test_try_model_from_training_rechecks_current_serving_eligibility", async () => {
    const h = connectHarness(createHarness());
    const model = trainedModel();
    const serving = { ...managedRun("serving"), progress: {} };
    let reply = () => Promise.resolve(h.response(200, model) as Response);
    const view = await show(h, runId, { [runId]: serving }, (url) =>
        url === `/v1/trained-models/${runId}` ? reply() : undefined,
    );
    const tryModel = view
        .getByRole("group", { name: "Run actions" })
        .getByRole("button", { name: "Try model" });

    await tryModel.click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("This model is not available for inference. Refresh its status.");
    expect(gotoCalls).toEqual([]);

    const ready = {
        ...model,
        serving: { ...model.serving, available: true, state: "serving" },
    };
    reply = () => Promise.resolve(h.response(200, ready));
    h.studio.inference.stream = true;
    await tryModel.click();
    await expect.poll(() => gotoCalls).toEqual(["/studio/inference"]);
    expect(h.studio.inference.model).toBe(model.serving.model);
    expect(h.studio.inference.stream).toBe(false);

    // A reply after the person moved on does not navigate.
    const late = deferred<Response>();
    reply = () => late.wait();
    await tryModel.click();
    await expect.poll(() => late.requested).toBe(true);
    h.studio.closeDetail();
    late.resolve(h.response(200, ready));
    await new Promise((r) => setTimeout(r, 0));
    expect(gotoCalls).toHaveLength(1);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("recovers a run first opened during a restart with a single read", async () => {
    const h = connectHarness(createHarness());
    const run = managedRun("training");
    let attempts = 0;
    const view = await show(h, runId, { [runId]: run }, (path) => {
        if (!path.includes("include_cases")) return;
        if (++attempts === 1)
            return Promise.resolve(
                h.response(502, {}, false, { "Retry-After": "17" }),
            );
    });
    await expect.element(view.getByText(/17 seconds/)).toBeVisible();
    expect(attempts).toBe(1);
    expect(await h.tick()).toBe(17000);
    await expect
        .element(view.getByRole("region", { name: "Status" }))
        .toBeVisible();
    expect(h.studio.detail?.title).toBe(run.request.name);
    expect(attempts).toBe(2);
    expect(writesOf(h.calls)).toEqual([]);
});

it("labels a cached run when the first refresh fails and lets the user retry", async () => {
    const h = connectHarness(createHarness());
    h.studio.managed.items = [managedRun("training")];
    const run = { ...managedRun("stopped"), revision: 4 };
    let attempts = 0;
    const view = await show(h, runId, { [runId]: run }, (path) => {
        if (!path.includes("include_cases")) return;
        if (++attempts === 1)
            return Promise.resolve(
                h.response(503, {}, false, { "Retry-After": "invalid" }),
            );
    });
    const retry = view.getByRole("button", { name: "Refresh run" });
    await expect.element(retry).toBeVisible();
    await expect
        .element(view.getByText(/Loading observations/))
        .not.toBeInTheDocument();
    expect(h.readTimers()).toHaveLength(0);
    await retry.click();
    await expect.poll(() => h.studio.managed.items[0]?.revision).toBe(4);
    await expect.element(retry).not.toBeInTheDocument();
    expect(attempts).toBe(2);
    expect(writesOf(h.calls)).toEqual([]);
});

it("updates status without waiting for a slow chart or starting duplicate metrics reads", async () => {
    const h = connectHarness(createHarness());
    const chart = deferred<Response>();
    const runs = { [runId]: managedRun("training") };
    await show(h, runId, runs, (url) =>
        url.endsWith("/metrics") ? chart.wait() : undefined,
    );
    await expect.poll(() => chart.requested).toBe(true);
    await expect.poll(() => h.readTimers().length).toBe(1);
    runs[runId] = managedRun("stopped", 2);
    expect(await h.tick()).toBe(3000);
    expect(h.studio.managed.items[0].revision).toBe(2);
    expect(h.calls.filter((c) => c.path.endsWith("/metrics"))).toHaveLength(1);
    chart.resolve(
        h.response(200, {
            run_id: runId,
            run_revision: 1,
            state: "not_reported",
        }),
    );
    expect(writesOf(h.calls)).toEqual([]);
});

it("continues run status while metrics are paused and retries only metrics on request", async () => {
    const h = connectHarness(createHarness());
    let attempts = 0;
    const view = await show(
        h,
        runId,
        { [runId]: managedRun("training") },
        (url) => {
            if (!url.endsWith("/metrics")) return;
            return Promise.resolve(
                ++attempts === 1
                    ? h.response(503, {}, false, { "Retry-After": "invalid" })
                    : h.response(200, {
                          run_id: runId,
                          run_revision: 1,
                          state: "not_reported",
                      }),
            );
        },
    );
    const retry = view.getByRole("button", { name: "Refresh metrics" });
    await expect.element(retry).toBeVisible();
    await expect
        .element(view.getByText(/No optimizer observations/))
        .not.toBeInTheDocument();
    await h.tick();
    expect(attempts).toBe(1);
    await retry.click();
    await expect
        .element(view.getByText(/No optimizer observations/))
        .toBeVisible();
    expect(attempts).toBe(2);
    expect(
        h.calls.filter((c) => c.path.includes("include_cases")),
    ).toHaveLength(2);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps a failed load visible without polling", async () => {
    const h = connectHarness(createHarness());
    const view = await show(h, runId, {}, (url) =>
        url === `/v1/managed-runs/${runId}?include_cases=true`
            ? Promise.resolve(h.response(404, { detail: "Run not found." }))
            : undefined,
    );
    await expect.element(view.getByRole("alert")).toBeVisible();
    expect(h.readTimers()).toHaveLength(0);
});

it("shows and stops a run older than the newest 100 loaded runs", async () => {
    const h = connectHarness(createHarness());
    h.studio.managed.items = Array.from({ length: 100 }, (_, i) => ({
        ...managedRun(),
        id: (i + 1).toString(16).padStart(32, "0"),
        created_at: `2026-12-10T00:00:${String(i % 60).padStart(2, "0")}Z`,
    }));
    const old = {
        ...managedRun("training"),
        created_at: "2026-01-01T00:00:00Z",
    };
    const stopping = { ...old, revision: 2, stop_requested: true };
    const view = await show(h, runId, { [runId]: old }, (url) =>
        url === `/v1/managed-runs/${runId}/stop`
            ? Promise.resolve(h.response(200, stopping))
            : undefined,
    );

    await expect
        .element(view.getByRole("region", { name: "Status" }))
        .toBeVisible();
    expect(h.studio.managed.items.some((r) => r.id === runId)).toBe(false);
    await expect
        .element(view.getByText("Loading run…"))
        .not.toBeInTheDocument();

    await view.getByRole("button", { name: "Stop run" }).click();
    await expect
        .element(view.getByRole("button", { name: "Stopping…" }))
        .toBeDisabled();
});

it("tests a new synthetic order on the serving model, with session and receipt checks", async () => {
    const h = connectHarness(createHarness());
    const model = "managed-" + runId;
    const run: CheckedManagedRun = {
        ...managedRun("serving"),
        request: {
            name: "orders",
            model: "tiny",
            source: { kind: "environments", id: "sample" },
            recipe: { method: "sft_env" },
        },
        progress: {
            training: { steps: 32, evidence_kind: "synthetic" },
            lease_expires_at: Date.now() / 1000 + 300,
            endpoint: { model },
            evaluation: {
                model,
                gate_passed: true,
                passed: 37,
                total: 37,
                execution_contract: { engine: "harbor", version: "0.28.0" },
                dataset_sha256:
                    "93ae1c9c06fdab804b634078e9d57f87d107fe570b1c051e65dc015478087e67",
            },
        },
    };
    const messages: string[][] = [];
    let remaining = 2;
    const view = await show(h, runId, { [runId]: run }, (url, opt) => {
        if (url.startsWith("/v1/managed-runs/" + runId + "/serve?"))
            return Promise.resolve(
                h.response(200, {
                    action: "reuse",
                    run_id: runId,
                    serving: {
                        available: true,
                        model,
                        session_id: runId,
                        requests_remaining: remaining,
                        max_output_tokens: 48,
                    },
                }),
            );
        if (url !== "/v1/chat/completions") return;
        const body = JSON.parse(String(opt.body));
        expect(body.model).toBe(model);
        const id = new Headers(opt.headers).get("Idempotency-Key");
        expect(id).toBeTruthy();
        messages.push(body.messages.map((m: { content: string }) => m.content));
        const content =
            messages.length === 1
                ? '{"tool":"erp.current_order","arguments":{}}'
                : '{"final":"release"}';
        return Promise.resolve(
            h.response(200, {
                id,
                model,
                choices: [{ finish_reason: "stop", message: { content } }],
                faraday: { id, endpoint: model, status: "completed" },
            }),
        );
    });
    await view.getByRole("button", { name: "Test hold" }).click();
    await expect.element(view.getByText(/Incorrect answer/)).toBeVisible();
    expect(messages.length).toBe(2);
    expect(messages[0]).toHaveLength(1);
    expect(messages[0][0]).not.toContain("hold");
    expect(messages[1][2]).toBe('Recorded tool result: {"status":"hold"}');
    remaining = 1;
    await view.getByRole("button", { name: "Test release" }).click();
    await expect.element(view.getByText(/needs two requests/)).toBeVisible();
    expect(messages).toHaveLength(2);
});

it("separates delivered tokens from tests and compares recorded cost to request time", async () => {
    const h = connectHarness(createHarness());
    const view = await show(h, runId, {
        [runId]: {
            ...managedRun("stopped"),
            inference_cost: {
                traffic: {
                    requests: 3,
                    completed: 2,
                    shadow_requests: 1,
                    basis: "recorded",
                    session_seconds: 600,
                    request_seconds: 25,
                    prompt_tokens: 60,
                    completion_tokens: 40,
                    session_usd: "0.45",
                    usd_per_1000_completed: "225",
                    usd_per_million: "4500",
                    request_estimated_usd: "0.025",
                    request_estimated_usd_per_million: "250",
                },
                session: {
                    prompt_tokens: 999,
                    completion_tokens: 777,
                    estimated_usd: "0.6",
                    effective_usd_per_million: "349.65",
                    served_requests: 4,
                },
            },
        },
    });
    const replies = view.getByRole("region", { name: "Delivered replies" });
    await expect.element(replies).toHaveTextContent("2 of 3 requests");
    await expect.element(replies).toHaveTextContent("Full session · Recorded");
    await expect.element(replies).toHaveTextContent("$4,500 per 1M tokens");
    await expect
        .element(replies)
        .toHaveTextContent("95.8% of time outside requests");
    await expect.element(replies).toHaveTextContent("$250 per 1M tokens");
    await expect
        .element(view.getByRole("region", { name: "Inference cost" }))
        .not.toHaveTextContent("999 / 777");
});

it("keeps time visible without turning a missing session rate into zero", async () => {
    const h = connectHarness(createHarness());
    const view = await show(h, runId, {
        [runId]: {
            ...managedRun("stopped"),
            inference_cost: {
                traffic: {
                    requests: 1,
                    completed: 1,
                    shadow_requests: 0,
                    basis: "unpriced",
                    session_seconds: 600,
                    request_seconds: 25,
                    prompt_tokens: 60,
                    completion_tokens: 40,
                },
            },
        },
    });
    const replies = view.getByRole("region", { name: "Delivered replies" });
    await expect.element(replies).toHaveTextContent(/1 of 1 request\b/);
    await expect.element(replies).toHaveTextContent("Rate unavailable");
    await expect.element(replies).toHaveTextContent("25 s");
    await expect.element(replies).not.toHaveTextContent("$");
    await expect
        .element(replies)
        .not.toHaveTextContent("token counts are missing");
});

it("shows the evaluation inside the full session estimate with measured token counts", async () => {
    const h = connectHarness(createHarness());
    const view = await show(h, runId, {
        [runId]: {
            ...managedRun("stopped"),
            inference_cost: {
                startup_estimated_usd: "0.11478916",
                graded: {
                    passed: 2,
                    total: 4,
                    errors: 0,
                    estimated_usd: "0.00139675",
                    usd_per_1000_passed: "0.69837387",
                    usd_per_1000_passed_with_startup: "58.09295164",
                },
                delivery: {
                    requests: 2,
                    completed: 2,
                    estimated_usd_per_1000_completed: "73.03425986",
                },
                evaluation: {
                    prompt_tokens: 252,
                    completion_tokens: 20,
                    estimated_usd: "0.00139675",
                    effective_usd_per_million: "5.1351",
                },
                session: {
                    prompt_tokens: 303,
                    completion_tokens: 24,
                    estimated_usd: "0.14606852",
                    effective_usd_per_million: "446.6927",
                    served_requests: 2,
                },
            },
        },
    });
    const region = view.getByRole("region", { name: "Inference cost" });
    const table = view.getByRole("table", { name: "Estimated inference cost" });
    await expect.element(table).toHaveAttribute("data-stacked");
    await expect
        .element(table.getByText(/446\.69/))
        .toHaveAttribute("data-label", "Per 1M tokens");
    await expect.element(region).toHaveTextContent("252 / 20");
    await expect.element(region).toHaveTextContent("303 / 24");
    await expect.element(region).toHaveTextContent("446.69");
    await expect.element(region).toHaveTextContent("2 of 4 cases passed");
    await expect
        .element(region)
        .toHaveTextContent("$0.698374 per 1,000 passing cases");
    await expect
        .element(region)
        .toHaveTextContent(
            "$58.092952 per 1,000 if this evaluation covers startup",
        );
    await expect
        .element(region)
        .toHaveTextContent("$73.03426 per 1,000 completed requests");
    await expect.element(region).toHaveTextContent("2 of 2 requests completed");
});

it("keeps a failed evaluation visible without dividing by zero", async () => {
    const h = connectHarness(createHarness());
    const view = await show(h, runId, {
        [runId]: {
            ...managedRun("stopped"),
            inference_cost: {
                graded: {
                    passed: 0,
                    total: 4,
                    errors: 1,
                    estimated_usd: "0.00139675",
                    usd_per_1000_passed: null,
                    usd_per_1000_passed_with_startup: null,
                },
            },
        },
    });
    const region = view.getByRole("region", { name: "Inference cost" });
    await expect.element(region).toHaveTextContent("0 of 4 cases passed");
    await expect.element(region).toHaveTextContent("1 error");
    await expect
        .element(region)
        .toHaveTextContent("Evaluation cost about $0.001397");
    await expect.element(region).not.toHaveTextContent("per 1,000");
});

it("shows failed requests without quoting a cost per delivery", async () => {
    const h = connectHarness(createHarness());
    const view = await show(h, runId, {
        [runId]: {
            ...managedRun("stopped"),
            inference_cost: {
                delivery: {
                    requests: 3,
                    completed: 0,
                    estimated_usd_per_1000_completed: null,
                },
            },
        },
    });
    const region = view.getByRole("region", { name: "Inference cost" });
    await expect.element(region).toHaveTextContent("0 of 3 requests completed");
    await expect.element(region).not.toHaveTextContent("per 1,000");
});

it("shows how many outputs were cut short and keeps inference off", async () => {
    const h = connectHarness(createHarness());
    const run = managedRun("evaluation_failed");
    run.progress = {
        evaluation: {
            passed: 0,
            total: 10,
            score: 0,
            min_score: 0.9,
            errors: 10,
            failure_counts: { length_limit: 10 },
            gate_passed: false,
        },
        reason: "Held-out evaluation did not pass",
    };
    const view = await show(h, runId, { [runId]: run });
    await expect
        .element(view.getByText(/10 of 10 replies hit the output limit/))
        .toBeVisible();
    expect(view.container.textContent).toContain("Hit the output limit");
    expect(view.container.textContent).not.toContain(
        "10 tests returned errors",
    );
});

it("explains a failed evaluation once and keeps its exact run available in MCP", async () => {
    const h = connectHarness(createHarness());
    const run = managedRun("evaluation_failed");
    run.progress = {
        evaluation: {
            passed: 0,
            total: 10,
            score: 0,
            min_score: 0.9,
            errors: 3,
            gate_passed: false,
        },
        reason: "Held-out evaluation did not pass",
    };
    const view = await show(h, runId, { [runId]: run });
    await expect
        .element(view.getByText(/3 tests returned errors/))
        .toBeVisible();
    expect(view.container.textContent).not.toContain(
        "Held-out evaluation did not pass",
    );
    await expect
        .element(view.getByRole("list", { name: "Stages" }))
        .toHaveTextContent("0 / 10 passed");
    await view.getByRole("button", { name: "Use MCP" }).click();
    await expect
        .poll(() => document.body.textContent)
        .toContain('"run_id":"' + runId + '"');
    expect(writesOf(h.calls)).toHaveLength(0);
});

const stepsPath = "/v1/managed-runs/" + runId + "/training-steps";
const fourth = {
    step: 4,
    bytes: 4096,
    review_sha256: "2".repeat(64),
    saved_at: "2026-12-12T11:04:00Z",
};
const retained = {
    run_id: runId,
    max_steps: 10,
    items: [fourth],
    next_before: null,
};
const verified = {
    ...fourth,
    run_id: runId,
    remaining_steps: 6,
    verified_at: "2026-12-12T12:00:00Z",
    compute_reserved: false,
};

it("reads private steps only when asked, verifies the exact receipt and starts no job", async () => {
    const h = connectHarness(createHarness());
    const run = { ...managedRun("failed"), private_steps: true };
    const view = await show(h, runId, { [runId]: run }, (url) => {
        if (url === stepsPath)
            return Promise.resolve(h.response(200, retained));
        if (url === stepsPath + "/verify")
            return Promise.resolve(h.response(200, verified));
        return undefined;
    });
    const expand = view.getByRole("button", { name: "View saves" });
    await expect.element(expand).toBeVisible();
    expect(h.calls.some((c) => c.path.startsWith(stepsPath))).toBe(false);
    await expand.click();
    await view.getByRole("button", { name: "Verify step 4" }).click();
    await expect
        .element(view.getByText("Step 4 verified · 6 steps left"))
        .toBeVisible();
    const clipboard = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
    await view.getByRole("button", { name: "Copy MCP arguments" }).click();
    const selection = { step: 4, review_sha256: fourth.review_sha256 };
    expect(JSON.parse(clipboard.mock.calls[0][0])).toEqual({
        run_id: runId,
        verify_step: selection,
    });
    const writes = writesOf(h.calls);
    expect(writes.map((c) => c.path)).toEqual([stepsPath + "/verify"]);
    expect(JSON.parse(String(writes[0].options.body))).toEqual(selection);
});

it("refuses another step or run returned after verification", async () => {
    const h = connectHarness(createHarness());
    const view = await show(
        h,
        runId,
        { [runId]: { ...managedRun(), private_steps: true } },
        (url) => {
            if (url === stepsPath)
                return Promise.resolve(h.response(200, retained));
            if (url === stepsPath + "/verify")
                return Promise.resolve(
                    h.response(200, { ...verified, step: 8 }),
                );
            return undefined;
        },
    );
    await view.getByRole("button", { name: "View saves" }).click();
    await view.getByRole("button", { name: "Verify step 4" }).click();
    await expect
        .element(view.getByText(/Couldn’t verify this step/))
        .toBeVisible();
    expect(view.getByText("Copy MCP arguments").query()).toBeNull();
});

it("prices a complete page of private saves locally and drops it when access changes", async () => {
    const h = connectHarness(createHarness());
    let count = 0;
    const view = await show(
        h,
        runId,
        { [runId]: { ...managedRun(), private_steps: true } },
        (url) => {
            if (url === stepsPath)
                return Promise.resolve(
                    ++count === 1
                        ? h.response(200, {
                              ...retained,
                              items: [{ ...fourth, bytes: 2 ** 30 }],
                          })
                        : h.response(409, { detail: "No longer approved" }),
                );
            return undefined;
        },
    );
    await view.getByRole("button", { name: "View saves" }).click();
    await view.getByText(/Private storage · 1 GiB · 1 save/).click();
    const input = view.getByLabelText("USD per GiB-month");
    await input.fill("0.024");
    await expect.element(view.getByText("$0.024 per month")).toBeVisible();
    await input.fill("-1");
    expect(view.getByText("$0.024 per month").query()).toBeNull();
    await expect.element(view.getByText(/Enter a rate/)).toBeVisible();
    expect(h.calls.filter((c) => c.path.startsWith(stepsPath))).toHaveLength(1);
    await view.getByRole("button", { name: "Refresh saves" }).click();
    await expect
        .element(view.getByText(/Couldn’t read the private saves/))
        .toBeVisible();
    expect(view.getByText(/Private storage/).query()).toBeNull();
    expect(
        view.getByRole("button", { name: "Verify step 4" }).query(),
    ).toBeNull();
    expect(writesOf(h.calls)).toHaveLength(0);
});

const partial = {
    ...retained,
    max_steps: 40,
    items: Array.from({ length: 25 }, (_, i) => ({
        ...fourth,
        step: 27 - i,
        bytes: 2 ** 20,
    })),
    next_before: 3,
};

it("only requests the storage total on demand and never counts a page as the whole run", async () => {
    const h = connectHarness(createHarness());
    const view = await show(
        h,
        runId,
        { [runId]: { ...managedRun(), private_steps: true } },
        (url) => {
            if (url === stepsPath)
                return Promise.resolve(h.response(200, partial));
            if (url === stepsPath + "?include_storage=true")
                return Promise.resolve(
                    h.response(200, {
                        ...partial,
                        storage: { count: 27, bytes: 27 * 2 ** 20 },
                    }),
                );
            if (url === stepsPath + "?before=3")
                return Promise.resolve(
                    h.response(200, {
                        ...retained,
                        max_steps: 40,
                        items: [
                            { ...fourth, step: 2 },
                            { ...fourth, step: 1 },
                        ],
                    }),
                );
            return undefined;
        },
    );
    await view.getByRole("button", { name: "View saves" }).click();
    await expect
        .element(view.getByRole("button", { name: "Total all saves" }))
        .toBeVisible();
    expect(view.getByText(/Private storage/).query()).toBeNull();
    await view.getByRole("button", { name: "Total all saves" }).click();
    await expect
        .element(view.getByText(/Private storage · 27 MiB · 27 saves/))
        .toBeVisible();
    await view.getByRole("button", { name: "Older steps" }).click();
    await expect
        .element(view.getByRole("button", { name: "Verify step 2" }))
        .toBeVisible();
    expect(view.getByText(/Private storage/).query()).toBeNull();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each([
    null,
    { count: 25, bytes: 25 * 2 ** 20 },
    { count: 26, bytes: 1 },
    { count: 99, bytes: 99 * 2 ** 20 },
])("hides a missing or inconsistent storage total %j", async (storage) => {
    const h = connectHarness(createHarness());
    const view = await show(
        h,
        runId,
        { [runId]: { ...managedRun(), private_steps: true } },
        (url) => {
            if (url === stepsPath)
                return Promise.resolve(h.response(200, partial));
            if (url === stepsPath + "?include_storage=true")
                return Promise.resolve(
                    h.response(200, { ...partial, storage }),
                );
            return undefined;
        },
    );
    await view.getByRole("button", { name: "View saves" }).click();
    await view.getByRole("button", { name: "Total all saves" }).click();
    await expect
        .element(view.getByText(/Couldn’t read the private saves/))
        .toBeVisible();
    expect(view.getByText(/Private storage/).query()).toBeNull();
    expect(writesOf(h.calls)).toHaveLength(0);
});

const usagePath = `/v1/managed-runs/${runId}/training-meter/verify`;

function heldRun(): CheckedManagedRun {
    return {
        ...managedRun("evaluation_failed", 7),
        compute: [
            {
                stage: "training",
                reserved_usd: "1.5",
                held_usd: "1.5",
                recorded_charge_usd: null,
            },
        ],
        compute_estimates: {
            training: {
                instance: "ml.g5.xlarge",
                seconds: 255,
                hourly_usd: "1.408",
                estimated_usd: "0.099733",
            },
        },
    };
}

it("only checks a held training job on request, with its exact revision and no billing write", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "admin" });
    const run = heldRun();
    const view = await show(h, runId, { [runId]: run }, (url, options) => {
        if (url !== usagePath) return;
        expect(options.method).toBe("POST");
        expect(JSON.parse(String(options.body))).toEqual({ revision: 7 });
        return Promise.resolve(
            h.response(200, {
                run_id: runId,
                revision: 7,
                instance: "ml.g5.xlarge",
                status: "usage_verified",
                billable_seconds: 255,
                checked_at: "2026-12-19T15:47:00Z",
            }),
        );
    });
    await view
        .getByRole("button", { name: "Compute and request details" })
        .click();
    const check = view.getByRole("button", {
        name: "Verify AWS training usage",
    });
    await expect.element(check).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
    await check.click();
    const evidence = view.getByText(
        /AWS confirmed 255 billable seconds on ml.g5.xlarge/,
    );
    await expect.element(evidence).toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(1);
    await expect
        .element(view.getByRole("table", { name: "Compute charges" }))
        .toHaveTextContent("Unrecorded");
    if (!h.studio.workspace) throw new Error("Missing test workspace");
    h.studio.workspace.workspace_role = "operator";
    await expect.element(check).not.toBeInTheDocument();
    await expect.element(evidence).not.toBeInTheDocument();
});

it("shows a canceled AWS wait without turning missing GPU time into a zero charge", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "admin" });
    const run = {
        ...heldRun(),
        phase: "stopped",
        stop_requested: true,
        compute_estimates: {},
        progress: { check_interrupted_training: true },
    };
    let ambiguous = false;
    const view = await show(h, runId, { [runId]: run }, (url, options) => {
        if (url !== usagePath) return;
        expect(JSON.parse(String(options.body))).toEqual({ revision: 7 });
        return Promise.resolve(
            h.response(200, {
                run_id: runId,
                revision: 7,
                status: "stopped_pending",
                pending_ms: 25183,
                checked_at: "2026-12-26T09:30:00Z",
                ...(ambiguous ? { billable_seconds: 0 } : {}),
            }),
        );
    });
    await view
        .getByRole("button", { name: "Compute and request details" })
        .click();
    const check = view.getByRole("button", {
        name: "Verify AWS training usage",
    });
    await check.click();
    await expect
        .element(view.getByText(/25.183s pending/))
        .toHaveTextContent(/charge is unknown/);
    await expect
        .element(view.getByRole("table", { name: "Compute charges" }))
        .toHaveTextContent("Unrecorded");
    ambiguous = true;
    await check.click();
    await expect
        .element(view.getByText(/Couldn’t verify AWS usage/))
        .toBeVisible();
    await expect
        .element(view.getByText(/25.183s pending/))
        .not.toBeInTheDocument();
});

it("discards AWS usage for a different receipt and keeps the hold", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "admin" });
    const view = await show(h, runId, { [runId]: heldRun() }, (url) => {
        if (url !== usagePath) return;
        return Promise.resolve(
            h.response(200, {
                run_id: sessionId,
                revision: 7,
                instance: "ml.g5.xlarge",
                status: "usage_verified",
                billable_seconds: 255,
                checked_at: "2026-12-19T15:47:00Z",
            }),
        );
    });
    await view
        .getByRole("button", { name: "Compute and request details" })
        .click();
    await view
        .getByRole("button", { name: "Verify AWS training usage" })
        .click();
    await expect
        .element(view.getByText(/Couldn’t verify AWS usage/))
        .toBeVisible();
    await expect
        .element(view.getByText(/AWS confirmed/))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(1);
});

it("hands off a private billing command per outstanding AWS stage without a network write", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "admin" });
    const run = heldRun();
    run.compute?.push({
        stage: "serving",
        held_usd: "2.00",
        recorded_charge_usd: null,
    });
    run.compute_estimates = {
        ...run.compute_estimates,
        serving: { instance: "ml.g6.xlarge", seconds: 320.25 },
    };
    const view = await show(h, runId, { [runId]: run });
    await view
        .getByRole("button", { name: "Compute and request details" })
        .click();
    await view.getByText("Check AWS billing").click();
    const clipboard = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
    await expect
        .element(view.getByText(/320.25 s · Rate unavailable/))
        .toBeVisible();
    await view.getByRole("button", { name: "Copy combined command" }).click();
    expect(clipboard).toHaveBeenLastCalledWith(
        `faraday managed aws-billing ${runId} both`,
    );
    await view
        .getByRole("button", { name: "Copy combined review command" })
        .click();
    expect(clipboard).toHaveBeenLastCalledWith(
        `faraday managed settle-aws ${runId}:training ${runId}:serving --request request.json --response response.json`,
    );
    await view.getByText("Check one stage").click();
    for (const stage of ["training", "serving"]) {
        const command = `faraday managed aws-billing ${runId} ${stage}`;
        await expect.element(view.getByText(command)).toBeVisible();
        await view
            .getByRole("button", { name: `Copy ${stage} command` })
            .click();
        expect(clipboard).toHaveBeenLastCalledWith(command);
        await view
            .getByRole("button", { name: `Copy ${stage} review command` })
            .click();
        expect(clipboard).toHaveBeenLastCalledWith(
            `faraday managed settle-aws ${runId}:${stage} --request request.json --response response.json`,
        );
    }
    expect(writesOf(h.calls)).toHaveLength(0);
    if (!h.studio.workspace) throw new Error("Missing test workspace");
    h.studio.workspace.workspace_role = "operator";
    await expect
        .element(view.getByText("Check AWS billing"))
        .not.toBeInTheDocument();
    await expect
        .element(view.getByText(/faraday managed settle-aws/))
        .not.toBeInTheDocument();
    await expect
        .element(view.getByText(/faraday managed aws-billing/))
        .not.toBeInTheDocument();
});

it.each(["active", "settled", "unknown", "unmetered", "non-AWS"])(
    "withholds command for %s usage",
    async (reason) => {
        const h = connectHarness(createHarness(), { workspace_role: "admin" });
        const run = heldRun();
        if (!run.compute || !run.compute_estimates)
            throw new Error("Missing test receipt");
        if (reason === "active") run.phase = "training";
        if (reason === "settled") run.compute[0].recorded_charge_usd = "0.00";
        if (reason === "unknown") run.compute[0].stage = "training --help";
        if (reason === "unmetered") run.compute_estimates.training.seconds = 0;
        if (reason === "non-AWS")
            run.compute_estimates.training.instance = "local";
        const view = await show(h, runId, { [runId]: run });
        await view
            .getByRole("button", { name: "Compute and request details" })
            .click();
        await expect
            .element(view.getByRole("table", { name: "Compute charges" }))
            .toBeVisible();
        await expect
            .element(view.getByText("Check AWS billing"))
            .not.toBeInTheDocument();
    },
);

it("shows original test order, full batch latency and exports all rows while filtered", async () => {
    const h = connectHarness(createHarness());
    const download = vi
        .spyOn(h.studio, "saveBlob")
        .mockImplementation(() => {});
    const run = managedRun("evaluation_failed");
    run.progress.evaluation = {
        passed: 1,
        total: 3,
        score: 1 / 3,
        errors: 1,
        batch_size: 2,
        batches: 2,
        min_score: 0.9,
        metric: "exact_match",
        gate_passed: false,
        synthetic_test_rows: { incorrect: [1], errors: [3] },
    };
    run.evaluation_cases = [
        {
            row: 1,
            result: "incorrect",
            batch: 2,
            latency_ms: 120,
            estimated_call_usd: null,
        },
        {
            row: 2,
            result: "correct",
            batch: 1,
            latency_ms: 83.25,
            estimated_call_usd: "0.000017500000",
        },
        {
            row: 3,
            result: "error",
            batch: 1,
            latency_ms: 83.25,
            estimated_call_usd: "0.000017500000",
        },
    ];
    const view = await show(h, runId, { [runId]: run });
    await view.getByText("Review test cases (3)").click();
    const table = view.getByRole("table", { name: "Synthetic test cases" });
    await expect.element(table.getByText("Unpriced")).toBeVisible();
    await expect
        .element(table.getByText("Correct", { exact: true }))
        .toBeVisible();
    await view
        .getByRole("checkbox", { name: "Only misses and errors (2)" })
        .click();
    await expect
        .element(table.getByText("Correct", { exact: true }))
        .not.toBeInTheDocument();
    await expect
        .element(table.getByText("Incorrect", { exact: true }))
        .toBeVisible();
    await expect
        .element(table.getByText("Error", { exact: true }))
        .toBeVisible();
    await expect.element(table.getByText("0.0000175")).toBeVisible();
    await view.getByRole("button", { name: "Download all as CSV" }).click();
    expect(download).toHaveBeenCalledOnce();
    const [blob, name] = download.mock.calls[0];
    expect(name).toBe("evaluation-" + runId.slice(0, 12) + ".csv");
    expect((await blob.text()).trim().split("\r\n")).toEqual([
        "test_row,result,batch,batch_latency_ms,estimated_call_usd",
        "1,incorrect,2,120,",
        "2,correct,1,83.25,0.000017500000",
        "3,error,1,83.25,0.000017500000",
    ]);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("renders all passing orders and hides a mismatched or unsafe report", async () => {
    const h = connectHarness(createHarness());
    const run = servableRun();
    run.progress.evaluation = {
        total: 1,
        passed: 1,
        errors: 0,
        score: 1,
        min_score: 0.9,
        metric: "exact_match",
        gate_passed: true,
    };
    run.evaluation_cases = [
        {
            row: 1,
            result: "correct",
            batch: 1,
            latency_ms: 50,
            estimated_call_usd: "0.000020000000",
        },
    ];
    const view = await show(h, runId, { [runId]: run });
    await view.getByText("Review test cases (1)").click();
    await expect
        .element(view.getByText("All correct", { exact: true }))
        .toBeVisible();
    view.unmount();
    run.evaluation_cases[0].estimated_call_usd = "=malformed";
    const other = connectHarness(createHarness());
    const bad = await show(other, runId, { [runId]: run });
    await expect
        .element(bad.getByRole("region", { name: "Evaluation" }))
        .toBeVisible();
    await expect
        .element(bad.getByText("Review test cases (1)"))
        .not.toBeInTheDocument();
    expect(writesOf(other.calls)).toHaveLength(0);
});

const reviewPath = stepsPath + "/cleanup-preview";
const saveNames = [
    "adapter_config.json",
    "adapter_model.safetensors",
    "optimizer.pt",
    "scheduler.pt",
    "rng_state.pth",
    "trainer_state.json",
    "recovery.json",
];
const earlier = { ...fourth, step: 2, bytes: 2 ** 30 };
const cleanupBody = {
    saved_before: "2026-12-13",
    keep_latest: 1,
    keep_steps: [],
};
const cleanupPage = {
    offset: 0,
    run_id: runId,
    preview_only: true,
    compute_reserved: false,
    active: false,
    request: cleanupBody,
    review_sha256: "c".repeat(64),
    total: { count: 2, bytes: earlier.bytes + fourth.bytes },
    verified_latest: verified,
    items: [
        { ...fourth, reason: "latest", files: saveNames },
        { ...earlier, reason: "eligible", files: saveNames },
    ],
    next_before: null,
    eligible: { count: 1, bytes: earlier.bytes },
};

async function cleanupPanel(response = {}) {
    const h = connectHarness(createHarness());
    let requests = 0;
    const view = await show(
        h,
        runId,
        { [runId]: { ...managedRun("failed"), private_steps: true } },
        (url) => {
            if (url === stepsPath)
                return Promise.resolve(
                    h.response(200, { ...retained, items: [fourth, earlier] }),
                );
            if (url === reviewPath)
                return Promise.resolve(
                    ++requests === 1
                        ? h.response(200, { ...cleanupPage, ...response })
                        : h.response(409, { detail: "Changed" }),
                );
            return undefined;
        },
    );
    await view.getByRole("button", { name: "View saves" }).click();
    await view.getByText(/Private storage · 1 GiB · 2 saves/).click();
    await view.getByText("Preview cleanup", { exact: true }).click();
    await view
        .getByLabelText("Saved before (UTC)")
        .fill(cleanupBody.saved_before);
    return { h, view };
}

it("reviews eligible private saves, lists files, prices locally and pins a recheck", async () => {
    const { h, view } = await cleanupPanel();
    expect(writesOf(h.calls)).toHaveLength(0);
    const more = view.getByLabelText("Also keep steps");
    await more.fill("2, 2");
    const submit = view.getByRole("button", { name: "Review saves" });
    await expect.element(submit).toBeDisabled();
    await more.fill("");
    await submit.click();
    await expect
        .element(view.getByText("1 of 2 eligible · 1 GiB"))
        .toBeVisible();
    await expect
        .element(view.getByText(/1 protected · Step 4 verified · 6 steps left/))
        .toBeVisible();
    await view.getByLabelText("USD per GiB-month").fill("0.025");
    await expect
        .element(view.getByText(/\$0.025 per month at your rate/))
        .toBeVisible();
    await view.getByText(/Step 2 · Eligible/).click();
    await expect.element(view.getByText("optimizer.pt").nth(1)).toBeVisible();
    const clipboard = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal("navigator", { clipboard: { writeText: clipboard } });
    await view.getByRole("button", { name: "Copy preview for MCP" }).click();
    const pinned = { ...cleanupBody, review_sha256: cleanupPage.review_sha256 };
    expect(JSON.parse(clipboard.mock.calls[0][0])).toEqual({
        run_id: runId,
        preview_step_cleanup: pinned,
    });
    await view.getByRole("button", { name: "Check again" }).click();
    await expect
        .element(view.getByText(/Couldn’t verify this preview/))
        .toBeVisible();
    expect(view.getByText(/1 of 2 eligible/).query()).toBeNull();
    const posts = writesOf(h.calls);
    expect(posts.map((c) => c.path)).toEqual([reviewPath, reviewPath]);
    expect(posts.map((c) => JSON.parse(String(c.options.body)))).toEqual([
        cleanupBody,
        pinned,
    ]);
});

it("clears the prior review as soon as the rule changes", async () => {
    const { view } = await cleanupPanel();
    await view.getByRole("button", { name: "Review saves" }).click();
    await expect.element(view.getByText(/1 of 2 eligible/)).toBeVisible();
    await view.getByLabelText("Also keep steps").fill("2");
    expect(view.getByText(/1 of 2 eligible/).query()).toBeNull();
    expect(view.getByText("Copy preview for MCP").query()).toBeNull();
});

it.each([
    { run_id: sessionId },
    { verified_latest: { ...verified, review_sha256: "b".repeat(64) } },
    { request: { ...cleanupBody, keep_steps: [2] } },
    { active: true },
    { eligible: { count: 2, bytes: earlier.bytes } },
    {
        items: [
            cleanupPage.items[0],
            { ...cleanupPage.items[1], files: ["/private/file"] },
        ],
    },
])("hides a stale or inconsistent preview %j", async (bad) => {
    const { view } = await cleanupPanel(bad);
    await view.getByRole("button", { name: "Review saves" }).click();
    await expect
        .element(view.getByText(/Couldn’t verify this preview/))
        .toBeVisible();
    expect(view.getByText("Copy preview for MCP").query()).toBeNull();
    expect(view.getByText(/eligible ·/).query()).toBeNull();
});

it("keeps save totals available to viewers without offering operator checks", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "viewer" });
    const view = await show(
        h,
        runId,
        { [runId]: { ...managedRun("failed"), private_steps: true } },
        (url) =>
            url === stepsPath
                ? Promise.resolve(h.response(200, retained))
                : undefined,
    );
    await view.getByRole("button", { name: "View saves" }).click();
    await view.getByText(/Private storage · 4 KiB · 1 save/).click();
    await expect
        .element(view.getByText(/An operator can verify files/))
        .toBeVisible();
    expect(
        view.getByText("Preview cleanup", { exact: true }).query(),
    ).toBeNull();
    expect(
        view.getByRole("button", { name: "Verify step 4" }).query(),
    ).toBeNull();
    await view.getByLabelText("USD per GiB-month").fill("0.025");
    await expect.element(view.getByText(/\$0.0001 per month/)).toBeVisible();
    h.studio.workspace!.workspace_role = "operator";
    await expect
        .element(view.getByText("Preview cleanup", { exact: true }))
        .toBeVisible();
    await expect
        .element(view.getByRole("button", { name: "Verify step 4" }))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});
