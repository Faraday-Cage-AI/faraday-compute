import { afterEach, expect, it, vi } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import Lab from "./local-lora.svelte";
import type { Trial } from "./local-lora.ts";

afterEach(() => vi.unstubAllGlobals());

const initial: Trial = {
    ready: true,
    sample: [["Order 3 has a hold.", "hold"]],
    recipe: {
        train: 150,
        cases: 2,
        steps: 100,
        epochs: 2,
        rank: 8,
        max_seconds: 600,
    },
    recipe_sha256: "a".repeat(64),
    attempt: null,
    progress: null,
    result_id: null,
    result: null,
};

const attempt = {
    run_id: "991a9bec-a857-4258-bbed-9b167902f16a",
    started_at: "2026-09-01T00:00:00Z",
    status: "running" as const,
    seconds: 24,
};

const completed: Trial = {
    ...initial,
    attempt: { ...attempt, status: "completed" },
    result_id: attempt.run_id,
    result: {
        train_seconds: 13,
        adapter_sha256: "b".repeat(64),
        base: { correct: 1, false_releases: 0, p50_ms: 12, p95_ms: 19 },
        tuned: { correct: 1, false_releases: 1, p50_ms: 11, p95_ms: 22 },
        rows: [
            {
                order: "Order 1 is blocked.",
                expected: "hold",
                base: "hold",
                tuned: "release",
                base_ms: 12,
                tuned_ms: 11,
            },
            {
                order: "Order 2 is ready.",
                expected: "release",
                base: "hold",
                tuned: "release",
                base_ms: 19,
                tuned_ms: 22,
            },
        ],
    },
};

it("only trains on click and reconciles an uncertain write without resubmission", async () => {
    const h = connectHarness(createHarness());
    const writes: unknown[] = [];
    h.route = async (path, options) => {
        if (path !== "/v1/local-lora") return h.normal(path);
        if (options.method === "POST") {
            writes.push(JSON.parse(String(options.body)));
            throw new Error("uncertain write");
        }
        return h.response(200, writes.length ? completed : initial);
    };
    const view = await render(Lab, { context: studioContext(h.studio) });
    const button = (name: string | RegExp) =>
        view.getByRole("button", { name });
    await expect.element(button("Train and compare")).toBeVisible();
    expect(writes).toHaveLength(0);
    await button("Train and compare").click();
    await expect.element(view.getByRole("alert")).toHaveTextContent(/Refresh/);
    expect(writes).toEqual([
        {
            approved: true,
            previous_id: null,
            run_id: expect.any(String),
            recipe_sha256: initial.recipe_sha256,
        },
    ]);
    await button("Refresh run").click();
    await button(/Review results/).click();
    await expect.element(view.getByText(/released one order/)).toBeVisible();
    await expect
        .element(view.getByRole("heading", { name: "Same accuracy" }))
        .toBeVisible();
    await expect
        .element(view.getByText(/1 fixed · 1 regression/))
        .toBeVisible();
    await button(/Changed · 2/).click();
    await expect.element(view.getByText("Order 1 is blocked.")).toBeVisible();
    await expect.element(view.getByText("Order 2 is ready.")).toBeVisible();
    await button(/Regressions · 1/).click();
    await expect.element(view.getByText("Order 1 is blocked.")).toBeVisible();
    await button(/Fixed · 1/).click();
    await expect.element(view.getByText("Order 2 is ready.")).toBeVisible();
    await button("Save report").click();
    expect(h.downloads).toHaveLength(1);
    expect(JSON.parse(await h.downloads[0].blob.text()).rows).toHaveLength(2);
    expect(writes).toHaveLength(1);
});

it("resumes a running job and stops only that ID", async () => {
    const h = connectHarness(createHarness());
    const writes: string[] = [];
    h.route = async (path, options) => {
        if (options.method === "POST") writes.push(path);
        return h.response(
            200,
            writes.length
                ? { ...initial, attempt: { ...attempt, status: "stopped" } }
                : {
                      ...initial,
                      attempt,
                      progress: { phase: "training", completed: 22 },
                  },
        );
    };
    const view = await render(Lab, { context: studioContext(h.studio) });
    await expect
        .element(view.getByText("Training LoRA · 22 / 100"))
        .toBeVisible();
    expect(writes).toHaveLength(0);
    await view.getByRole("button", { name: "Stop run" }).click();
    await expect.element(view.getByText("Training stopped.")).toBeVisible();
    expect(writes).toEqual(["/v1/local-lora/" + attempt.run_id + "/stop"]);
});
