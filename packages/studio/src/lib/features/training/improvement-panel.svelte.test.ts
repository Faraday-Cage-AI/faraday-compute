import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import ImprovementPanel from "./improvement-panel.svelte";
import { savedDraft } from "./testing/draft-fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

it("reviews limits, starts only the reviewed run and polls for a confirmation veto", async () => {
    const h = connectHarness(createHarness());
    const draft = savedDraft();
    const root = "/v1/improvements";
    const option = {
        draft_digest: draft.digest,
        step_limit: 100,
        trial_limit: 4,
    };
    const plan = {
        draft_digest: draft.digest,
        run_id: "a".repeat(64),
        method: "sft",
        steps_per_trial: 42,
        trials: 3,
        metric: "exact_match",
        min_accuracy_pct: 75,
        max_p95_ms: 50,
        min_latency_reduction_pct: 15,
        required_count: 3,
        confirmation_count: 10,
        search_count: 25,
        timeout_seconds: 300,
        max_rank: 16,
        base_model_sha256: "b".repeat(64),
    };
    const score = {
        total: 25,
        correct: 20,
        p50_ms: 10,
        p95_ms: 40,
        elapsed_ms: 355,
    };
    const started = {
        plan,
        state: "running",
        phase: "training",
        active_trial: 1,
        history: [],
    };
    const result = {
        ...started,
        state: "kept",
        stop: "trial_limit",
        history: [
            { number: 0, decision: "baseline", score },
            {
                number: 1,
                decision: "improved",
                score: { ...score, correct: 24 },
            },
        ],
        confirmation: {
            required: { correct: 2, total: 3 },
            baseline: { correct: 7, total: 10 },
            candidate: { correct: 8, total: 10 },
            decision: "regression",
            regressions: 1,
        },
    };
    const writes: unknown[] = [];
    h.route = async (path, options) => {
        if (path.startsWith(root + "?draft_id="))
            return h.response(200, { items: [option] });
        if (options.method === "POST") {
            writes.push(JSON.parse(String(options.body)));
            return path === root + "?explain=true"
                ? h.response(202, started)
                : h.response(200, plan);
        }
        if (path === root + "/" + plan.run_id + "?explain=true")
            return h.response(200, result);
        return h.normal(path);
    };
    await render(ImprovementPanel, {
        props: { draft },
        context: studioContext(h.studio),
    });
    const button = (name: string) => page.getByRole("button", { name });
    await page.getByLabelText("Min. accuracy (%)").fill("75");
    await page.getByLabelText("p95 limit (ms)").fill("50");
    const speed = page.getByLabelText("Time reduction on a tie (%)");
    await speed.fill("100");
    await expect.element(button("Review trials")).toBeDisabled();
    await speed.fill("15");
    await button("Review trials").click();
    await expect
        .element(page.getByText(/cut p95 and total time by ≥\s+15%/))
        .toBeVisible();
    await expect
        .element(page.getByText(/10\s+separate confirmation cases/))
        .toBeVisible();
    await expect
        .element(page.getByText(/19\/25 in search,\s+8\/10 in confirmation/))
        .toBeVisible();
    expect(writes).toHaveLength(1);
    await expect
        .element(
            page.getByText(/Required checks · 3\s+· Every case must\s+pass/),
        )
        .toBeVisible();
    await button("Start trials").click();
    await expect.element(page.getByText(/Trial 1 of 3/)).toBeVisible();
    expect(writes).toEqual([
        expect.objectContaining({
            trials: 3,
            min_accuracy_pct: 75,
            max_p95_ms: 50,
            min_latency_reduction_pct: 15,
            draft_digest: draft.digest,
        }),
        { request: writes[0], approved_run_id: plan.run_id },
    ]);
    await h.tick();
    await expect.element(page.getByText("Kept the baseline")).toBeVisible();
    await expect
        .element(page.getByText(/7\/10\s+→\s+8\/10\s+correct/))
        .toBeVisible();
    await expect.element(page.getByText("Lost cases")).toBeVisible();
    await expect
        .element(page.getByText(/Required checks · 2\/3 passed/))
        .toBeVisible();
    expect(h.studio.polls.has("training.improvement")).toBe(false);

    // The next approval must show only the new plan, regardless of past results.
    plan.required_count = 5;
    plan.run_id = "c".repeat(64);
    await button("Review trials").click();
    await expect
        .element(
            page.getByText(/Required checks · 5\s+· Every case must\s+pass/),
        )
        .toBeVisible();
    await expect.element(page.getByText(/2\/3 passed/)).not.toBeInTheDocument();
    await expect.element(button("Start trials")).toBeEnabled();
    await button("Edit limits").click();
    await expect
        .element(page.getByText(/Required checks · 2\/3 passed/))
        .toBeVisible();
    expect(writes).toHaveLength(3);
});

it.each(["search", "confirmation"])(
    "explains the %s shortfall on reopening without a new trial",
    async (stage) => {
        const h = connectHarness(createHarness(), { workspace_role: "viewer" });
        const draft = savedDraft();
        const id = "a".repeat(64);
        const search = stage === "search";
        const result = {
            plan: {
                draft_digest: draft.digest,
                min_accuracy_pct: 80,
                run_id: id,
                metric: "exact_match",
            },
            state: "kept",
            phase: "finished",
            stop: search ? "below_target" : "trial_limit",
            confirmation: search
                ? null
                : {
                      baseline: { correct: 6, total: 16 },
                      candidate: { correct: 12, total: 16 },
                      decision: "below_target",
                      regressions: 0,
                  },
            accuracy_gap: {
                stage,
                trial: 1,
                correct: search ? 20 : 12,
                total: search ? 32 : 16,
                required: search ? 26 : 13,
                short_by: search ? 6 : 1,
                unused_confirmation_cases: search ? 16 : 0,
            },
            history: [],
        };
        h.route = async (path) => {
            if (path.startsWith("/v1/improvements?draft_id="))
                return h.response(200, {
                    items: [
                        {
                            draft_digest: draft.digest,
                            step_limit: 100,
                            trial_limit: 3,
                            latest_run_id: id,
                        },
                    ],
                });
            expect(path).toBe("/v1/improvements/" + id + "?explain=true");
            return h.response(200, result);
        };
        await render(ImprovementPanel, {
            props: { draft },
            context: studioContext(h.studio),
        });
        const section = page.getByRole("region", { name: "Auto improve" });
        if (search) {
            await expect
                .element(section)
                .toHaveTextContent(
                    "Trial 1 · Search · 20/32 correct 80% target 6 more correct answers needed (26/32).",
                );
            await expect
                .element(section)
                .toHaveTextContent("Confirmation skipped · 16 cases reserved.");
        } else {
            await expect
                .element(section)
                .toHaveTextContent(
                    "Trial 1 · Confirmation · 12/16 correct 80% target 1 more correct answer needed (13/16).",
                );
            await expect
                .element(section)
                .not.toHaveTextContent("Confirmation skipped");
        }
        expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
    },
);

it("hides the control without a matching operator profile", async () => {
    const h = connectHarness(createHarness());
    h.route = async () => h.response(200, { items: [] });
    await render(ImprovementPanel, {
        props: { draft: savedDraft() },
        context: studioContext(h.studio),
    });
    await expect
        .element(page.getByText("Auto improve"))
        .not.toBeInTheDocument();
});

it("keeps the reviewed plan available after the worker explicitly refuses a start", async () => {
    const h = connectHarness(createHarness());
    const draft = savedDraft();
    const root = "/v1/improvements";
    const option = {
        draft_digest: draft.digest,
        step_limit: 100,
        trial_limit: 4,
    };
    const plan = {
        draft_digest: draft.digest,
        run_id: "a".repeat(64),
        method: "sft",
        steps_per_trial: 10,
        trials: 3,
        metric: "exact_match",
        confirmation_count: 10,
        search_count: 25,
        timeout_seconds: 300,
        max_rank: 16,
        base_model_sha256: "b".repeat(64),
    };
    let starts = 0;
    const reads: string[] = [];
    h.route = async (path) => {
        if (path.startsWith(root + "?draft_id="))
            return h.response(200, { items: [option] });
        if (path === root + "/preview") return h.response(200, plan);
        if (path === root + "?explain=true") {
            starts++;
            if (starts === 1)
                return h.response(409, { detail: "Worker busy" }, false, {
                    "X-Faraday-Request-Accepted": "false",
                });
            return h.response(202, {
                plan,
                state: "running",
                phase: "training",
                active_trial: 1,
                history: [],
            });
        }
        if (path.startsWith(root + "/")) reads.push(path);
        return h.normal(path);
    };
    await render(ImprovementPanel, {
        props: { draft },
        context: studioContext(h.studio),
    });
    const button = (name: string) => page.getByRole("button", { name });
    await button("Review trials").click();
    await button("Start trials").click();
    await expect.element(button("Start trials")).toBeEnabled();
    await expect.element(button("Check original run")).not.toBeInTheDocument();
    expect(starts).toBe(1);
    expect(reads).toEqual([]);
    await button("Start trials").click();
    await expect.element(page.getByText(/Trial 1 of 3/)).toBeVisible();
    expect(starts).toBe(2);
});

it("offers a retry when the catalog fails and recovers without starting a run", async () => {
    const h = connectHarness(createHarness());
    const draft = savedDraft();
    let failed = true;
    h.route = async () =>
        failed
            ? h.response(409, { detail: "Check operator profiles" })
            : h.response(200, {
                  items: [
                      {
                          draft_digest: draft.digest,
                          step_limit: 100,
                          trial_limit: 3,
                      },
                  ],
              });
    await render(ImprovementPanel, {
        props: { draft },
        context: studioContext(h.studio),
    });
    await expect
        .element(page.getByRole("alert"))
        .toHaveTextContent("Could not check Auto improve availability.");
    failed = false;
    await page.getByRole("button", { name: "Retry Auto improve" }).click();
    await expect
        .element(page.getByRole("button", { name: "Review trials" }))
        .toBeVisible();
    expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
});

it("shows the saved limits to viewers without offering a start action", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "viewer" });
    const draft = savedDraft();
    h.route = async (path) =>
        path.startsWith("/v1/improvements?")
            ? h.response(200, {
                  items: [
                      {
                          draft_digest: draft.digest,
                          step_limit: 100,
                          trial_limit: 3,
                          latest_run_id: "a".repeat(64),
                      },
                  ],
              })
            : h.response(200, {
                  state: "kept",
                  plan: {
                      draft_digest: draft.digest,
                      run_id: "a".repeat(64),
                      metric: "exact_match",
                      min_accuracy_pct: 82,
                      max_p95_ms: 350,
                  },
                  stop: "below_target",
                  history: [],
              });
    await render(ImprovementPanel, {
        props: { draft },
        context: studioContext(h.studio),
    });
    await expect.element(page.getByText("Kept the baseline")).toBeVisible();
    await expect.element(page.getByText(/Accuracy ≥ 82%/)).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Review trials" }))
        .not.toBeInTheDocument();
});

it.each([
    ["ml.g5.4xlarge", "A10G", false],
    ["ml.g6.2xlarge", "L4", true],
] as const)(
    "shows the %s hold before sending a paid approval and resumes the same job",
    async (instance, gpu, balance) => {
        const h = connectHarness(createHarness());
        const draft = savedDraft();
        const root = "/v1/improvements";
        const preset = {
            ...(balance ? { order_balance: "v1" } : {}),
            trials: 3,
            patience: 2,
            min_accuracy_pct: 80,
            max_p95_ms: null,
        };
        const option = {
            draft_digest: draft.digest,
            step_limit: 42,
            trial_limit: 3,
            aws_preset: preset,
        };
        const aws = {
            instance_type: instance,
            ...(balance ? { hourly_usd: "1.222" } : {}),
            job_name: "fc-auto-abc",
            region: "us-east-1",
            hold_cents: 73,
            runtime_seconds: 1050,
        };
        const plan = {
            ...preset,
            ...(balance ? { order_grades: "ABC" } : {}),
            aws,
            draft_digest: draft.digest,
            base_model_sha256: "c".repeat(64),
            run_id: "b".repeat(64),
            steps_per_trial: 42,
            timeout_seconds: 850,
            search_count: 32,
            confirmation_count: 16,
        };
        const order_coverage = {
            single_example_grades: "C",
            missing_confirmation_grades: "BC",
        };
        const writes: unknown[] = [];
        const phases = [
            "pending",
            "downloading",
            "offline",
            "training",
            "uploading",
        ];
        h.route = async (path, options) => {
            if (path.startsWith(root + "?draft_id="))
                return h.response(200, { items: [option] });
            if (options.method === "POST") {
                writes.push(JSON.parse(String(options.body)));
                if (
                    path ===
                    root + "/preview" + (balance ? "?coverage=true" : "")
                )
                    return h.response(
                        200,
                        balance ? { ...plan, order_coverage } : plan,
                    );
                return h.response(202, {
                    plan,
                    state: "running",
                    phase: "checking",
                    history: [],
                });
            }
            if (
                path === root + "/" + plan.run_id + "?explain=true" &&
                phases.length
            ) {
                const phase = phases.shift();
                return h.response(200, {
                    plan,
                    state: "running",
                    ...(phase === "offline"
                        ? {
                              phase: "downloading",
                              status_issue: "aws_access_required",
                          }
                        : { phase }),
                    history: [],
                });
            }
            if (path === root + "/" + plan.run_id + "?explain=true")
                return h.response(200, {
                    plan,
                    state: "kept",
                    phase: "finished",
                    stop: "below_target",
                    billable_seconds: 390,
                    ...(balance
                        ? { estimated_compute_usd: "0.132383", order_coverage }
                        : {}),
                    accuracy_gap: {
                        stage: "search",
                        trial: 1,
                        correct: 20,
                        total: 32,
                        required: 26,
                        short_by: 6,
                        unused_confirmation_cases: 16,
                    },
                    history: [],
                });
            return h.normal(path);
        };
        await render(ImprovementPanel, {
            props: { draft },
            context: studioContext(h.studio),
        });
        await page.getByRole("button", { name: "Review trials" }).click();
        await expect
            .element(page.getByText(/\$0.73 budget hold/))
            .toBeVisible();
        await expect
            .element(page.getByText(new RegExp("1 × " + gpu)))
            .toBeVisible();
        if (balance)
            await expect
                .element(page.getByText(/Order balance · Stock/))
                .toBeVisible();
        await expect
            .element(
                page.getByText(/26\/32 in search,\s+13\/16 in confirmation/),
            )
            .toBeVisible();
        if (balance) {
            const warning = page.getByRole("note", { name: "QA coverage" });
            await expect
                .element(warning)
                .toHaveTextContent(/Only one training example per grade · C/);
            await expect
                .element(warning)
                .toHaveTextContent(/Missing from confirmation · B, C/);
            await expect
                .element(page.getByText(/Training covers QA A, B, C/))
                .toBeVisible();
            await expect
                .element(page.getByText(/Other grades require manual review/))
                .toBeVisible();
        }
        expect(writes).toEqual([expect.objectContaining(preset)]);
        await page
            .getByRole("button", { name: "Start paid AWS trials" })
            .click();
        await expect
            .element(page.getByText("Checking AWS submission"))
            .toBeVisible();
        expect(writes[1]).toEqual({
            request: writes[0],
            approved_run_id: plan.run_id,
            approved_hold_cents: 73,
        });
        for (const stage of [
            "Waiting for an instance",
            "Downloading training inputs",
            "AWS updates paused",
            "Running training and evaluation",
            "Saving results to S3",
        ]) {
            await h.tick();
            await expect.element(page.getByText(stage)).toBeVisible();
            if (stage === "AWS updates paused") {
                await expect
                    .element(
                        page.getByText(
                            /Last update · Downloading training inputs/,
                        ),
                    )
                    .toBeVisible();
                await expect
                    .element(page.getByText(/Charges may\s+continue/))
                    .toBeVisible();
                expect(writes).toHaveLength(2);
                expect(h.studio.polls.has("training.improvement")).toBe(true);
            }
            if (stage === "Running training and evaluation") {
                await expect
                    .element(page.getByText("AWS updates paused"))
                    .not.toBeInTheDocument();
                expect(writes).toHaveLength(2);
            }
        }
        await h.tick();
        if (balance)
            await expect
                .element(page.getByText("$0.1324 estimated compute"))
                .toBeVisible();
        else
            await expect
                .element(page.getByText(/estimated compute/))
                .not.toBeInTheDocument();
        await expect
            .element(page.getByText(/390 billable seconds/))
            .toBeVisible();
        await expect
            .element(page.getByText("6 more", { exact: true }))
            .toBeVisible();
        expect(writes).toHaveLength(2);
    },
);

it("recovers a lost AWS submission on the same job and shows only verified regression evidence", async () => {
    const h = connectHarness(createHarness());
    const draft = savedDraft();
    const id = "a".repeat(64),
        root = "/v1/improvements",
        caseId = "case-" + "b".repeat(40);
    const preset = {
        trials: 3,
        patience: 2,
        min_accuracy_pct: 75,
        max_p95_ms: null,
    };
    const plan = {
        ...preset,
        draft_digest: draft.digest,
        run_id: id,
        method: "sft",
        metric: "exact_match",
        steps_per_trial: 36,
        timeout_seconds: 500,
        search_count: 32,
        confirmation_count: 16,
        max_rank: 8,
        base_model_sha256: "f".repeat(64),
        aws: {
            job_name: "fc-auto-test",
            instance_type: "ml.g5.4xlarge",
            region: "us-east-1",
            hold_cents: 73,
            hourly_usd: "2.03",
            runtime_seconds: 680,
        },
    };
    let starts = 0,
        reads = 0;
    h.route = async (path, options) => {
        if (path.startsWith(root + "?draft_id="))
            return h.response(200, {
                items: [
                    {
                        draft_digest: draft.digest,
                        aws_preset: preset,
                        step_limit: 90,
                        trial_limit: 3,
                    },
                ],
            });
        if (path === root + "/preview") return h.response(200, plan);
        if (options.method === "POST") {
            starts++;
            throw new TypeError("connection lost");
        }
        expect(path).toBe(root + "/" + id + "?explain=true");
        if (++reads === 1)
            return h.response(200, {
                plan,
                state: "running",
                phase: "checking",
                history: [],
                status_issue: "aws_unconfirmed",
            });
        if (reads === 2)
            return h.response(200, {
                plan,
                state: "running",
                phase: "training",
                history: [],
            });
        return h.response(200, {
            plan,
            state: "kept",
            phase: "finished",
            history: [],
            case_refs: [
                { position: 3, stage: "confirmation", case_id: caseId },
            ],
            confirmation: {
                challenger: 2,
                decision: "regression",
                baseline: { total: 16, correct: 9 },
                candidate: { total: 16, correct: 11 },
                regressions: 1,
                losses: [{ position: 3, reason: "incorrect" }],
            },
            diagnosis: {
                trial: 2,
                stage: "confirmation",
                reason: "regression",
                proposal: "Review missed decisions.",
                stop_rule: "Stop after two missed gains.",
                spend: {
                    estimate_usd: "0.067667",
                    previous_hold_cents: 73,
                    note: "Review a new quote.",
                },
            },
        });
    };
    await render(ImprovementPanel, {
        props: { draft },
        context: studioContext(h.studio),
    });
    const button = (name: string) => page.getByRole("button", { name });
    await button("Review trials").click();
    await button("Start paid AWS trials").click();
    await expect
        .element(page.getByText("AWS has not confirmed this job"))
        .toBeVisible();
    await expect
        .element(button("Start paid AWS trials"))
        .not.toBeInTheDocument();
    await h.tick();
    await expect
        .element(page.getByText("Running training and evaluation"))
        .toBeVisible();
    await h.tick();
    const analysis = page.getByRole("region", { name: "Run analysis" });
    await expect
        .element(analysis)
        .toHaveTextContent("$0.0677 at the same rate and runtime");
    await expect
        .element(analysis)
        .toHaveTextContent("Stop after two missed gains.");
    await button("Inspect confirmation losses").click();
    await expect.element(analysis.getByText(caseId)).toBeVisible();
    expect(starts).toBe(1);
    expect(reads).toBe(3);
    expect(h.studio.polls.has("training.improvement")).toBe(false);
});

it("follows the accuracy bar to a lost tool choice and checks access again on reopen", async () => {
    const h = connectHarness(createHarness());
    const draft = savedDraft(),
        id = "c".repeat(64),
        caseId = "d".repeat(64);
    const root = "/v1/improvements";
    const loss = { position: 2, reason: "wrong_tool", step: 2 };
    const score = { correct: 5, total: 10, p50_ms: 1, p95_ms: 4 };
    const current = { ...score, correct: 4 };
    let inspections = 0;
    h.route = async (path, options) => {
        expect(options.method).not.toBe("POST");
        if (path.startsWith(root + "?draft_id="))
            return h.response(200, {
                items: [
                    {
                        draft_digest: draft.digest,
                        trial_limit: 3,
                        step_limit: 300,
                        latest_run_id: id,
                    },
                ],
            });
        if (path === root + "/" + id + "?explain=true")
            return h.response(200, {
                plan: {
                    run_id: id,
                    draft_digest: draft.digest,
                    metric: "replay",
                },
                phase: "finished",
                state: "kept",
                stop: "patience",
                history: [
                    {
                        number: 2,
                        parent: 1,
                        decision: "regression",
                        regressions: 1,
                        score: current,
                        settings: null,
                        losses: [loss],
                    },
                ],
                case_refs: [{ stage: "search", position: 2, case_id: caseId }],
            });
        expect(path).toBe(
            root +
                "/" +
                id +
                "/case?stage=search&trial=2&position=2&case_id=" +
                caseId,
        );
        if (++inspections > 1)
            return h.response(409, { detail: "private canary" });
        return h.response(200, {
            run_id: id,
            case_id: caseId,
            stage: "search",
            trial: 2,
            reference_trial: 1,
            position: 2,
            reference: score,
            candidate: current,
            failure: { ...loss, selected_call: 1 },
            steps: [
                {
                    step: 1,
                    tool: 1,
                    arguments: 0,
                    result: "string",
                    fixture: "stock-full",
                },
                {
                    step: 2,
                    tool: 2,
                    arguments: 1,
                    result: "object",
                    fixture: null,
                },
            ],
        });
    };
    await render(ImprovementPanel, {
        props: { draft },
        context: studioContext(h.studio),
    });
    const click = (name: string) => page.getByRole("button", { name }).click();
    await click("Inspect trial 2, 4/10 correct");
    await expect.element(page.getByText(caseId)).toBeVisible();
    expect(inspections).toBe(0);
    await click("Compare checkpoints");
    const detail = page.getByRole("region", { name: "Checkpoint comparison" });
    await expect.element(detail).toHaveTextContent("Tool 2");
    await expect.element(detail).toHaveTextContent("stock");
    await expect.element(detail).toHaveTextContent("Values hidden");
    await expect
        .element(detail)
        .toHaveTextContent("Token probabilities unavailable");
    await click("Hide comparison");
    await click("Compare checkpoints");
    await expect.element(detail).not.toBeInTheDocument();
    await expect
        .element(page.getByText(/Could not verify this case/))
        .toBeVisible();
    await expect
        .element(page.getByText(/private canary/))
        .not.toBeInTheDocument();
    expect(inspections).toBe(2);
});

it("opens prior trials for the same draft without exposing a new action", async () => {
    const h = connectHarness(createHarness());
    const draft = savedDraft(),
        latest = "a".repeat(64),
        older = "b".repeat(64);
    const entry = (run_id: string) => ({
        run_id,
        trials: 3,
        min_accuracy_pct: 80,
        at: "2026-09-11T03:35:12+00:00",
        state: "kept",
    });
    h.route = async (path, options) => {
        expect(options.method).not.toBe("POST");
        if (path.startsWith("/v1/improvements?draft_id=")) {
            expect(path).toContain("&history=true");
            return h.response(200, {
                items: [
                    {
                        draft_digest: draft.digest,
                        trial_limit: 3,
                        step_limit: 300,
                        latest_run_id: latest,
                        runs: [entry(latest), entry(older)],
                    },
                ],
            });
        }
        const old = path.includes(older);
        return h.response(200, {
            plan: {
                run_id: old ? older : latest,
                method: "sft",
                draft_digest: draft.digest,
                metric: "exact_match",
            },
            phase: "finished",
            state: "kept",
            stop: "patience",
            history: old
                ? [
                      {
                          number: 1,
                          parent: 0,
                          decision: "regression",
                          regressions: 2,
                          score: null,
                          settings: null,
                      },
                  ]
                : [],
        });
    };
    await render(ImprovementPanel, {
        props: { draft },
        context: studioContext(h.studio),
    });
    const select = page.getByRole("combobox", { name: "Run history" });
    await select.selectOptions(older);
    await page.getByText("Trial 1 vs base · 2 lost passes").click();
    await expect
        .element(page.getByText("Only the total is available for this trial."))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Review trials" }))
        .not.toBeInTheDocument();
    await select.selectOptions(latest);
    await expect
        .element(page.getByRole("button", { name: "Review trials" }))
        .toBeEnabled();
    expect(h.calls.every((c) => c.options.method !== "POST")).toBe(true);
});
