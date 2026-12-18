import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { createHarness, connectHarness } from "#lib/test/studio-harness.ts";
import FinalTestPanel from "./final-test-panel.svelte";

const run = "1".repeat(64);
const artifact = "a".repeat(64);
const path = "/v1/improvements/" + run;
const button = (name: string) => page.getByRole("button", { name });
const input = (name: string) => page.getByRole("textbox", { name });
const prediction = "d".repeat(64);
const reference = "3bac391d-9d79-430b-8d60-e3d4729ebab7";
const answer = {
    output: "hold",
    status: "answered",
    input_tokens: 12,
    output_tokens: 2,
    replayed_calls: 0,
    ms: 4.3,
};

async function mount({
    workflow = false,
    viewer = false,
    improved = true,
    fail = false,
    bad = false,
} = {}) {
    const h = connectHarness(
        createHarness(),
        viewer ? { workspace_role: "viewer" } : {},
    );
    const calls: { path: string; body: unknown }[] = [];
    const checkpoint = {
        run_id: run,
        trial: 3,
        artifact_sha256: artifact,
        metric: workflow ? "replay" : "exact_match",
        source_id: "8".repeat(64),
        test_sha256: "9".repeat(64),
        base_model_sha256: "7".repeat(64),
        evidence_kind: "synthetic",
        cases: 8,
    };
    const baseline = { correct: 3, total: 8, p50_ms: 4, p95_ms: 6 };
    h.route = async (url, o) => {
        if (url === path + "/final-test")
            return h.response(200, {
                test: {
                    plan: checkpoint,
                    state: "completed",
                    decision: improved ? "improved" : "regression",
                    regressions: improved ? 0 : 1,
                    baseline,
                    candidate: { ...baseline, correct: 7 },
                },
            });
        const body = JSON.parse(String(o.body));
        calls.push({ path: url, body });
        if (url === path + "/predict/preview") {
            return h.response(200, {
                prediction_id: prediction,
                plan: {
                    checkpoint,
                    review_id: reference,
                    calls_per_input: workflow ? [1] : [0, 0],
                    max_completion_length: 16,
                    timeout_seconds: 60,
                },
            });
        }
        if (fail) return h.response(503, { detail: "Connection lost" });
        return h.response(200, {
            prediction_id: bad ? "b".repeat(64) : prediction,
            retained: false,
            provider_requests: 0,
            seconds: 3.52,
            predictions: workflow
                ? [{ ...answer, replayed_calls: 1 }]
                : [answer, { ...answer, output: "ship" }],
        });
    };
    await render(FinalTestPanel, {
        props: { runId: run, artifact, viewer },
        context: studioContext(h.studio),
    });
    await expect.element(page.getByText("7/8")).toBeVisible();
    return { calls, h };
}

async function quick() {
    await page.getByRole("checkbox", { name: "One per line" }).click();
    await input("Try checkpoint").fill("lot-1000 low\nlot-1000 full");
    await button("Review prediction").click();
    await expect.element(button("Run prediction")).toBeVisible();
}

it("keeps fresh predictions out of failed tests and viewer sessions", async () => {
    await mount({ improved: false });
    expect(button("Review prediction").query()).toBeNull();
});
it("respects the workspace viewer role on improved tests", async () => {
    await mount({ viewer: true });
    expect(input("Try checkpoint").query()).toBeNull();
});

it("previews the exact examples, predicts in order and clears stale answers", async () => {
    const { calls } = await mount();
    await quick();
    const body = {
        evidence_kind: "synthetic",
        examples: [
            { prompt: "lot-1000 low", calls: [] },
            { prompt: "lot-1000 full", calls: [] },
        ],
    };
    expect(calls).toEqual([{ path: path + "/predict/preview", body }]);
    await expect.element(input("Try checkpoint")).toBeDisabled();
    await button("Edit inputs").click();
    expect(button("Run prediction").query()).toBeNull();
    await button("Review prediction").click();
    await button("Run prediction").click();
    await expect.element(page.getByText("hold", { exact: true })).toBeVisible();
    await expect.element(page.getByText("ship", { exact: true })).toBeVisible();
    await expect.element(page.getByText(/3.52 s total/)).toBeVisible();
    expect(calls).toHaveLength(3);
    expect(calls[2]).toEqual({
        path: path + "/predict",
        body: {
            ...body,
            review_id: reference,
            approved_prediction_id: prediction,
            approved: true,
        },
    });
    await input("Try checkpoint").fill("edited");
    expect(page.getByText("ship", { exact: true }).query()).toBeNull();
    await button("Clear").click();
    await expect.element(button("Review prediction")).toBeDisabled();
});

it("only submits the recorded task and results shown for a workflow", async () => {
    const { calls } = await mount({ workflow: true });
    await input("Try checkpoint").fill("lot-1000 lookup");
    await button("Add recorded result").click();
    await input("Tool name").fill("stock");
    await input("Description").fill("Read status");
    await input("Recorded result").fill("low");
    await button("Review prediction").click();
    await button("Run prediction").click();
    await expect.element(page.getByText(/1 recorded step/)).toBeVisible();
    expect(calls[0].body).toEqual({
        evidence_kind: "synthetic",
        examples: [
            {
                prompt: "lot-1000 lookup",
                calls: [
                    {
                        name: "stock",
                        description: "Read status",
                        arguments: {},
                        result: "low",
                    },
                ],
            },
        ],
    });
});

it.each([{ fail: true }, { bad: true }])(
    "consumes an uncertain or mismatched receipt without redispatch %o",
    async (mode) => {
        const { calls, h } = await mount(mode);
        await quick();
        await button("Run prediction").click();
        await expect.element(button("Review prediction")).toBeVisible();
        await expect.poll(() => h.studio.notice.error).toBe(true);
        expect(button("Run prediction").query()).toBeNull();
        expect(page.getByText("ship", { exact: true }).query()).toBeNull();
        expect(calls).toHaveLength(2);
    },
);
