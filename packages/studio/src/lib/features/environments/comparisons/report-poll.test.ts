import { expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openEnvironmentReport } from "../open.ts";
import { reportPaused } from "./messages.ts";
import { ReportView } from "./report-poll.svelte.ts";
import { report, runId } from "./testing/fixtures.ts";
import type { ComparisonReport } from "./types.ts";

const worker = vi.hoisted(() => ({
    refreshEnvironmentWorker: vi.fn(async () => {}),
}));
vi.mock("#lib/features/environments/list/worker.ts", () => worker);

const reportUrl = `/v1/environments/reports/${runId}`;

/** A harness whose report reads wait until the test answers them, oldest first. */
function pending() {
    const h = connectHarness(createHarness());
    const reads: ((body: ComparisonReport) => void)[] = [];
    const stops: ((body: ComparisonReport) => void)[] = [];
    h.route = (path, options) => {
        if (path === reportUrl && !options.method)
            return new Promise((resolve) =>
                reads.push((body) => resolve(h.response(200, body))),
            );
        if (path === `${reportUrl}/stop`)
            return new Promise((resolve) =>
                stops.push((body) => resolve(h.response(200, body))),
            );
        return h.normal(path);
    };
    return { h, reads, stops };
}

const writes = (h: Harness) =>
    h.calls.filter((c) => c.options.method === "POST");

/** Starts the oldest read timer without waiting for its read. */
function fire(h: Harness): { delay: number; done: Promise<unknown> } {
    const [id, timer] = h.readTimers()[0] ?? [];
    if (id === undefined || !timer) throw new Error("No read is scheduled");
    h.timers.delete(id);
    return { delay: timer.delay, done: Promise.resolve(timer.fn()) };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

it("test_report_polling_discards_stale_reads_and_stops_on_disconnect", async () => {
    const { h, reads, stops } = pending();
    openEnvironmentReport(h.studio, runId);
    const view = new ReportView(h.studio, runId);
    const opened = view.open();
    await settle();
    reads.shift()?.(report("running", 0));
    await opened;
    expect(h.readTimers().map(([, t]) => t.delay)).toEqual([1000]);

    const first = fire(h);
    await settle();
    await view.poll(); // one outstanding read only
    expect(reads).toHaveLength(1);

    const stopped = view.stop();
    await settle();
    stops.shift()?.(report("stopping", 1));
    await stopped;
    reads.shift()?.(report("running", 0));
    await first.done;
    expect(view.report?.execution?.state).toBe("stopping");
    expect(view.report?.responses_received).toBe(1);
    expect(view.status).toBe(
        "stopping · 1 response received · Updating automatically",
    );
    expect(h.readTimers()).toHaveLength(1);
    await view.stop(); // a stopping run is not asked again
    expect(writes(h)).toHaveLength(1);

    const next = fire(h);
    await settle();
    h.studio.closeDetail();
    reads.shift()?.(report("completed", 3));
    await next.done;
    expect(view.report?.execution?.state).toBe("stopping");
    expect(h.readTimers()).toHaveLength(0);

    openEnvironmentReport(h.studio, runId);
    const again = new ReportView(h.studio, runId);
    const reopened = again.open();
    await settle();
    reads.shift()?.(report("running", 1));
    await reopened;
    const disconnected = fire(h);
    await settle();
    h.studio.disconnect(false);
    reads.shift()?.(report("completed", 3));
    await disconnected.done;
    expect(again.report?.execution?.state).toBe("running");
    expect(h.studio.environmentReports).toEqual([]);
    expect(writes(h)).toHaveLength(1);
    expect(worker.refreshEnvironmentWorker).not.toHaveBeenCalled();
});

it("keeps the last result while respecting the gateway wait and the local backoff", async () => {
    const h = connectHarness(createHarness());
    let wait = "";
    h.route = (path) =>
        path !== reportUrl
            ? h.normal(path)
            : wait
              ? h.response(502, {}, false, { "Retry-After": wait })
              : h.response(200, report("running", 1));
    openEnvironmentReport(h.studio, runId);
    const view = new ReportView(h.studio, runId);
    await view.open();
    wait = "12";
    expect(await h.tick()).toBe(1000);
    expect(view.status).toContain("Checking again in 12 seconds");
    expect(view.report?.responses_received).toBe(1);
    wait = "1";
    expect(await h.tick()).toBe(12000);
    expect(view.status).toContain("Checking again in 5 seconds");
    wait = "1, 2";
    expect(await h.tick()).toBe(5000);
    expect(view.status).toBe(reportPaused);
    expect(h.readTimers()).toHaveLength(0);
    expect(writes(h)).toHaveLength(0);
});

it("test_comparison_read_recovery_is_bounded_resets_on_success_and_stops_after_navigation", async () => {
    const h = connectHarness(createHarness());
    let mode = "healthy";
    let reads = 0;
    const fetch = h.route;
    h.route = async (path, options) => {
        if (path !== reportUrl) return fetch(path, options);
        reads++;
        if (mode === "offline") throw new Error("PRIVATE-UPSTREAM");
        if (mode === "forbidden")
            return h.response(403, { detail: "PRIVATE-DENIAL" });
        return h.response(200, report("running", 1));
    };
    // Unreachable reads reject before the route runs, as a failed fetch does.
    h.studio.env.fetch = async (path, options) => {
        h.calls.push({ path, options: options as never });
        return h.route(path, options ?? {});
    };
    openEnvironmentReport(h.studio, runId);
    const view = new ReportView(h.studio, runId);
    await view.open();
    expect(view.status).toBe(
        "running · 1 response received · Updating automatically",
    );

    mode = "offline";
    const delays: number[] = [];
    while (h.readTimers().length) delays.push(await h.tick());
    expect(delays).toEqual([1000, 2000, 5000, 15000, 30000]);
    expect(reads).toBe(6);
    expect(view.report?.responses_received).toBe(1);
    expect(view.status).toBe(reportPaused);
    expect(view.warning).toBe(true);
    expect(view.status).not.toMatch(/PRIVATE/);

    mode = "healthy";
    await view.poll();
    expect(view.readFailures).toBe(0);
    expect(view.warning).toBe(false);
    mode = "offline";
    expect(await h.tick()).toBe(1000);
    expect(view.status).toMatch(/last saved result/);
    expect(view.status).toBe(
        "Connection interrupted. Showing the last saved result. Checking again in 2 seconds. No run was retried.",
    );
    const [[, retry]] = h.readTimers();
    expect(retry.delay).toBe(2000);

    h.studio.closeDetail();
    expect(h.readTimers()).toHaveLength(0);
    const before = reads;
    await retry.fn();
    expect(reads).toBe(before);

    mode = "healthy";
    openEnvironmentReport(h.studio, runId);
    const fresh = new ReportView(h.studio, runId);
    await fresh.open();
    mode = "forbidden";
    await h.tick();
    expect(h.readTimers()).toHaveLength(0);
    expect(fresh.status).toBe(reportPaused);
    expect(fresh.status).not.toMatch(/PRIVATE/);
    expect(writes(h)).toHaveLength(0);
});

it("keeps finished reports among the loaded ones and refreshes the worker once a run ends", async () => {
    const h = connectHarness(createHarness());
    let state = "running";
    h.route = async (path) =>
        path === reportUrl ? h.response(200, report(state, 2)) : h.normal(path);
    h.studio.environmentReports = [report("queued", 0)];
    openEnvironmentReport(h.studio, runId);
    const view = new ReportView(h.studio, runId);
    await view.open();
    expect(h.studio.environmentReports).toHaveLength(1);
    expect(h.studio.environmentReports[0].status).toBe("running");
    state = "completed";
    await h.tick();
    expect(h.studio.environmentReports[0].status).toBe("completed");
    expect(worker.refreshEnvironmentWorker).toHaveBeenCalledWith(h.studio);
    expect(h.readTimers()).toHaveLength(0);
    view.dispose();
});

it("reports an unknown stop outcome and lets the stop be tried again", async () => {
    const h = connectHarness(createHarness());
    h.route = async (path) =>
        path === reportUrl
            ? h.response(200, report("running", 0))
            : path === `${reportUrl}/stop`
              ? h.response(500, { detail: "Request failed" })
              : h.normal(path);
    openEnvironmentReport(h.studio, runId);
    const view = new ReportView(h.studio, runId);
    await view.open();
    await expect(view.stop()).rejects.toThrow("Request failed");
    expect(view.status).toBe(
        "Stop outcome unknown. Refresh this report to check whether it was saved.",
    );
    expect(view.stopping).toBe(false);
});
