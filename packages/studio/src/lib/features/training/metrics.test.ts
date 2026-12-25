import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
} from "#lib/test/studio-harness.ts";
import {
    downloadManagedMetrics,
    managedMetricsWarning,
    metricNumber,
    newManagedMetricsView,
    refreshManagedMetrics,
    trainingMetricChart,
    trainingMetricKeys,
    trainingMetricPoints,
    validateTrainingMetrics,
    type TrainingMetrics,
} from "./metrics.ts";
import { writesOf } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

const id = "run";
const run = (revision = 1, digest = "a") => ({
    id,
    revision,
    progress: { training_metrics: { digest } },
});
const fixture = (): TrainingMetrics => ({
    run_id: id,
    run_revision: 1,
    phase: "training",
    state: "reported",
    snapshot: {
        steps: 3,
        max_steps: 80,
        observed_at: "2026-12-10T16:00:00Z",
        omitted_values: 1,
        points: [1, 2, 3].map((step) => ({
            step,
            elapsed_seconds: step / 2,
            values: { loss: 2 - step, reward: step / 4 },
        })),
    },
});

describe("training metric chart", () => {
    it("test_chart_uses_actual_steps_including_zero_negative_and_missing_metrics", () => {
        const points = trainingMetricPoints(fixture().snapshot, "loss");
        const chart = trainingMetricChart(points, "loss", 360);
        expect(chart?.width).toBe(360);
        expect(chart?.dots.map((d) => d.title)).toEqual([
            "Step 1: 1",
            "Step 2: 0",
            "Step 3: -1",
        ]);
        expect(JSON.stringify(chart)).not.toMatch(/NaN|Infinity/);
        expect(chart?.label).toBe("Loss, 3 recorded observations");
        expect(trainingMetricPoints(fixture().snapshot, "kl")).toHaveLength(0);
        expect(metricNumber(null)).toBe("Unknown");
        expect(metricNumber(0)).toBe("0");
        expect(
            JSON.stringify(
                trainingMetricChart([{ step: 1, values: { loss: 0 } }], "loss"),
            ),
        ).not.toMatch(/NaN/);
        const rates = trainingMetricChart(
            [
                { step: 1, values: { learning_rate: 0.0001 } },
                { step: 2, values: { learning_rate: 0.00001 } },
            ],
            "learning_rate",
            360,
        );
        expect(rates?.ticks.some((t) => t.label.includes("e-5"))).toBe(true);
        expect(trainingMetricChart([], "loss")).toBeNull();
        expect(trainingMetricKeys(fixture().snapshot)).toEqual([
            "loss",
            "reward",
        ]);
        const invalid = {
            ...fixture().snapshot!,
            points: [
                { step: 0, values: { loss: 1 } },
                { step: 1.5, values: { loss: 1 } },
                { step: 2, values: { loss: Number.NaN } },
            ],
        };
        expect(trainingMetricKeys(invalid)).toEqual([]);
    });
});

describe("managed run metrics", () => {
    it("test_refresh_preserves_metric_selection_and_exports_without_requests", async () => {
        const h = connectHarness(createHarness());
        const view = newManagedMetricsView(id);
        h.route = async () => response(200, fixture());
        await refreshManagedMetrics(h.studio, view, run(), () => true);
        expect(view.data?.snapshot?.steps).toBe(3);
        view.metric = "reward";
        await refreshManagedMetrics(h.studio, view, run(), () => true);
        expect(h.calls).toHaveLength(1);
        h.route = async () => response(200, { ...fixture(), run_revision: 2 });
        await refreshManagedMetrics(h.studio, view, run(2, "b"), () => true);
        expect(h.calls).toHaveLength(2);
        expect(view.metric).toBe("reward");
        downloadManagedMetrics(h.studio, view);
        expect(h.downloads.map((d) => d.filename)).toEqual([
            "run-training-metrics.json",
        ]);
        expect(JSON.parse(await h.downloads[0].blob.text())).toEqual({
            ...fixture(),
            run_revision: 2,
        });
        expect(writesOf(h.calls)).toHaveLength(0);
        expect(
            h.calls.every((c) => c.path === "/v1/managed-runs/run/metrics"),
        ).toBe(true);
    });

    it("test_stale_replies_and_missing_history_cannot_reopen_or_fake_progress", async () => {
        const h = connectHarness(createHarness());
        let current = true;
        const reply = deferred<Response>();
        h.route = () => reply.wait();
        const view = newManagedMetricsView(id);
        const pending = refreshManagedMetrics(
            h.studio,
            view,
            run(),
            () => current,
        );
        current = false;
        reply.resolve(response(200, fixture()));
        await pending;
        expect(view.data).toBeNull();
        expect(view.error).toBe(false);
        downloadManagedMetrics(h.studio, view);
        expect(h.downloads).toHaveLength(0);

        current = true;
        h.route = async () =>
            response(200, {
                run_id: id,
                run_revision: 1,
                state: "not_reported",
            });
        await refreshManagedMetrics(h.studio, view, run(), () => current);
        expect(view.data?.state).toBe("not_reported");
        expect(view.data?.snapshot).toBeUndefined();
        expect(() =>
            validateTrainingMetrics({ ...fixture(), run_revision: 0 }, run()),
        ).toThrow(/incomplete/);
        expect(() =>
            validateTrainingMetrics({ ...fixture(), run_id: "other" }, run()),
        ).toThrow(/incomplete/);
        expect(() =>
            validateTrainingMetrics({ ...fixture(), state: "live" }, run()),
        ).toThrow(/incomplete/);
    });

    it("keeps a metrics wait across newer run revisions without losing the new digest", async () => {
        const clock = vi.spyOn(Date, "now").mockReturnValue(1000);
        const h = connectHarness(createHarness());
        const view = newManagedMetricsView(id);
        h.route = async () => response(503, {}, false, { "Retry-After": "60" });
        await refreshManagedMetrics(h.studio, view, run(), () => true);
        expect(managedMetricsWarning(view)).toBe(
            "Could not load training metrics.",
        );
        h.route = async () => response(200, { ...fixture(), run_revision: 3 });
        clock.mockReturnValue(60999);
        await refreshManagedMetrics(h.studio, view, run(2, "b"), () => true);
        expect(h.calls).toHaveLength(1);
        clock.mockReturnValue(61000);
        await refreshManagedMetrics(h.studio, view, run(3, "c"), () => true);
        expect(h.calls).toHaveLength(2);
        expect(view.digest).toBe("c");
        expect(view.error).toBe(false);
        expect(writesOf(h.calls)).toEqual([]);
    });

    it("test_temporarily_unavailable_metrics_keep_the_last_observations", async () => {
        const clock = vi.spyOn(Date, "now").mockReturnValue(0);
        const h = connectHarness(createHarness());
        const view = newManagedMetricsView(id);
        h.route = async () => response(200, fixture());
        await refreshManagedMetrics(h.studio, view, run(), () => true);
        h.route = async () => {
            throw new Error("offline");
        };
        await refreshManagedMetrics(h.studio, view, run(2, "b"), () => true);
        expect(managedMetricsWarning(view)).toBe(
            "Updates interrupted. Showing the last saved observations.",
        );
        expect(view.data?.snapshot?.steps).toBe(3);
        clock.mockReturnValue(3000);
        h.route = async () =>
            response(200, {
                ...fixture(),
                run_revision: 2,
                state: "unavailable",
            });
        await refreshManagedMetrics(h.studio, view, run(2, "b"), () => true);
        expect(managedMetricsWarning(view)).toBe(
            "Metrics unavailable. Showing any previously saved observations.",
        );
        expect(view.data?.snapshot?.steps).toBe(3);
        expect(writesOf(h.calls)).toHaveLength(0);
    });
});
