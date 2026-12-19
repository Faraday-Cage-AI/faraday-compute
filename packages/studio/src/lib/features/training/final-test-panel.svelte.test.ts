import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { createHarness, connectHarness } from "#lib/test/studio-harness.ts";
import FinalTestPanel from "./final-test-panel.svelte";

const id = "a".repeat(64);
const base = "/v1/improvements/" + id + "/final-test";
const plan = {
    run_id: id,
    trial: 2,
    cases: 50,
    artifact_sha256: "b".repeat(64),
    test_sha256: "c".repeat(64),
    source_id: "d".repeat(64),
    base_model_sha256: "e".repeat(64),
    evidence_kind: "synthetic",
    timeout_seconds: 180,
    min_accuracy_pct: 80,
    max_p95_ms: 45,
};
const preview = { plan, test_id: "f".repeat(64) };
const complete = {
    plan,
    state: "completed",
    decision: "regression",
    regressions: 2,
    baseline: { correct: 20, total: 50, p50_ms: 6, p95_ms: 20 },
    candidate: { correct: 46, total: 50, p50_ms: 3, p95_ms: 11 },
};
const button = (name: string) => page.getByRole("button", { name });
const props = { runId: id, artifact: plan.artifact_sha256, viewer: false };

it("reviews a single use, cancels, then recovers an interrupted start by reading status", async () => {
    const h = connectHarness(createHarness());
    let started = false;
    const starts: unknown[] = [];
    let reads = 0;
    h.route = async (path, options) => {
        if (path === base + "/preview") {
            expect(options.method).toBe("POST");
            return h.response(200, preview);
        }
        expect(path).toBe(base);
        if (options.method === "POST") {
            starts.push(JSON.parse(String(options.body)));
            started = true;
            return h.response(503, { detail: "Reply lost" });
        }
        if (!started) return h.response(200, { test: null });
        reads++;
        return h.response(200, {
            test: reads === 1 ? { plan, state: "running" } : complete,
        });
    };
    await render(FinalTestPanel, { props, context: studioContext(h.studio) });
    await button("Review final test").click();
    await expect
        .element(page.getByText(/reserved test set once/))
        .toBeVisible();
    await button("Cancel").click();
    expect(starts).toHaveLength(0);
    await button("Review final test").click();
    await button("Run final test").click();
    await expect
        .element(page.getByText(/Comparing the base model/))
        .toBeVisible();
    await h.tick();
    await expect
        .element(page.getByText(/Lost previously correct answers/))
        .toBeVisible();
    await expect.element(page.getByText(/28 fixed/)).toBeVisible();
    await expect.element(page.getByText("46/50")).toBeVisible();
    expect(starts).toEqual([{ approved_test_id: preview.test_id }]);
    expect(h.studio.polls.has("training.finalTest")).toBe(false);
    expect(button("Run final test").query()).toBeNull();
});

it("labels an earlier test separately and never allows reuse", async () => {
    const h = connectHarness(createHarness());
    const prior = {
        ...complete,
        plan: {
            ...plan,
            run_id: "9".repeat(64),
            artifact_sha256: "0".repeat(64),
        },
    };
    h.route = async (path, options) => {
        expect(path).toBe(base);
        expect(options.method).not.toBe("POST");
        return h.response(200, {
            test: null,
            test_used: true,
            previous_test: prior,
        });
    };
    await render(FinalTestPanel, { props, context: studioContext(h.studio) });
    await expect
        .element(page.getByText(/Another comparison used/))
        .toBeVisible();
    await page.getByText(/Earlier test ·/).click();
    await expect
        .element(page.getByText(/Earlier\s+checkpoint 46\/50/))
        .toBeVisible();
    expect(button("Review final test").query()).toBeNull();
    expect(
        page.getByText(/Lost previously correct answers/).query(),
    ).toBeNull();
});

it("keeps untested data read only for viewers", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "viewer" });
    h.route = async () => h.response(200, { test: null });
    await render(FinalTestPanel, {
        props: { ...props, viewer: true },
        context: studioContext(h.studio),
    });
    await expect
        .element(page.getByText(/Compare this checkpoint/))
        .toBeVisible();
    expect(button("Review final test").query()).toBeNull();
});

it("shows why lower p95 alone did not win a tie", async () => {
    const h = connectHarness(createHarness());
    h.route = async (path) => {
        if (path !== base) return h.normal(path);
        return h.response(200, {
            test: {
                ...complete,
                plan: { ...plan, min_latency_reduction_pct: 20 },
                decision: "no_gain",
                regressions: 0,
                baseline: {
                    ...complete.baseline,
                    correct: 46,
                    elapsed_ms: 540,
                },
                candidate: { ...complete.candidate, elapsed_ms: 512 },
            },
        });
    };
    await render(FinalTestPanel, { props, context: studioContext(h.studio) });
    await expect.element(page.getByText("Time target missed")).toBeVisible();
    await expect.element(page.getByText("Total ms")).toBeVisible();
    await expect.element(page.getByText("540.0")).toBeVisible();
    await expect.element(page.getByText("512.0")).toBeVisible();
});
