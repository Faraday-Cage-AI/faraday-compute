import { afterEach, describe, expect, it, vi } from "vitest";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
    until,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { refreshTraceData } from "../data.ts";
import {
    newTraceLiveState,
    stopTraceWatch,
    traceWatchPoll,
    tracePageChanged,
} from "../live.ts";
import { loadMoreTraces } from "./load-more.ts";
import {
    syncTraceWatch,
    toggleTraceWatch,
    traceLivePresentation,
    traceTokenRejected,
    traceWatchLifecycle,
} from "./watch.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const page = (id: string) => ({
    items: [
        {
            id,
            project: "demo",
            status: "metadata_only",
            body: { workflow: "test" },
        },
    ],
    errors: [] as unknown[],
    next_cursor: null as number | null,
});

function watching(): Harness {
    const h = connectHarness(createHarness());
    h.studio.page = "traces";
    h.route = async (path) =>
        path === "/v1/traces" ? response(200, page("new")) : h.normal(path);
    return h;
}

const ids = (h: Harness) => h.studio.traces.items.map((record) => record.id);
const offline = () => Promise.reject(new TypeError("PRIVATE-UPSTREAM"));

describe("trace inbox watch", () => {
    it("live reads are serial, bounded and only use metadata routes", async () => {
        const h = watching();
        const { studio } = h;
        const api = vi.spyOn(studio, "api");
        studio.filter = "erp";
        syncTraceWatch(studio);
        syncTraceWatch(studio);
        expect(h.readTimers()).toHaveLength(1);

        expect(await h.tick()).toBe(0);
        expect(h.calls).toHaveLength(4);
        expect(ids(h)).toEqual(["new"]);
        expect(studio.filter).toBe("erp");
        expect(studio.traceLive.checkedAt).toBeTypeOf("number");
        expect(studio.traceLive.phase).toBe("current");

        h.route = async (path) =>
            path === "/v1/traces"
                ? response(200, page("arrived"))
                : h.normal(path);
        expect(await h.tick()).toBe(10000);
        expect(ids(h)).toEqual(["arrived"]);
        expect(h.readTimers()).toHaveLength(1);
        expect([...new Set(h.calls.map((c) => c.path))].sort()).toEqual([
            "/v1/inference/trace-delivery",
            "/v1/trace-credentials",
            "/v1/traces",
            "/v1/traces/retention",
        ]);
        expect(h.calls.every((c) => c.options.method === undefined)).toBe(true);
        expect(
            api.mock.calls.every(
                ([, options]) =>
                    options?.method === undefined &&
                    options?.timeoutMs === 10000,
            ),
        ).toBe(true);

        stopTraceWatch(studio);
        expect(h.readTimers()).toHaveLength(0);
    });

    it("updates stop while hidden, offline or reviewing and resume with a fresh check", async () => {
        const h = watching();
        const { studio } = h;
        syncTraceWatch(studio);
        await h.tick();
        const [[, scheduled]] = h.readTimers();

        vi.stubGlobal("document", { hidden: true });
        traceWatchLifecycle(studio);
        expect(h.readTimers()).toHaveLength(0);
        const before = h.calls.length;
        await scheduled.fn();
        expect(h.calls).toHaveLength(before);
        vi.stubGlobal("document", { hidden: false });
        traceWatchLifecycle(studio);
        expect(await h.tick()).toBe(0);

        studio.openDetail({
            key: "trace:new",
            title: "Trace",
            label: "Trace review",
            view: "trace",
        });
        syncTraceWatch(studio);
        expect(h.readTimers()).toHaveLength(0);
        expect(traceLivePresentation(studio).detail).toMatch(
            /return to the inbox/,
        );
        studio.closeDetail();
        traceWatchLifecycle(studio);
        expect(await h.tick()).toBe(0);

        h.online = false;
        traceWatchLifecycle(studio);
        expect(h.readTimers()).toHaveLength(0);
        expect(traceLivePresentation(studio).title).toBe("Offline");
        h.online = true;
        traceWatchLifecycle(studio);
        expect(await h.tick()).toBe(0);

        studio.page = "environments";
        syncTraceWatch(studio);
        expect(h.readTimers()).toHaveLength(0);
        studio.page = "traces";
        tracePageChanged(studio);
        syncTraceWatch(studio);
        expect(await h.tick()).toBe(0);
    });

    it("an early failure waits for the slow batch before scheduling a retry", async () => {
        const h = watching();
        const { studio } = h;
        const delivery = deferred<Response>();
        h.route = (path) =>
            path === "/v1/traces"
                ? offline()
                : path === "/v1/inference/trace-delivery"
                  ? delivery.wait()
                  : h.normal(path);
        syncTraceWatch(studio);
        const loading = h.tick();
        await until(() => delivery.requested);
        expect(h.calls).toHaveLength(4);
        expect(h.readTimers()).toHaveLength(0);
        expect(studio.traceLive.phase).toBe("checking");

        delivery.resolve(response(200, {}));
        await loading;
        expect(h.readTimers().map(([, timer]) => timer.delay)).toEqual([2000]);
        expect(studio.traceLive.phase).toBe("retrying");
    });

    it("pause, navigation and disconnect ignore an in-flight snapshot", async () => {
        for (const action of ["pause", "navigate", "disconnect"]) {
            const h = watching();
            const { studio } = h;
            studio.traceLive = newTraceLiveState();
            studio.traces = page("retained");
            const read = deferred<Response>();
            h.route = (path) =>
                path === "/v1/traces" ? read.wait() : h.normal(path);
            syncTraceWatch(studio);
            const loading = h.tick();
            await until(() => read.requested);
            expect(h.readTimers()).toHaveLength(0);

            if (action === "pause") toggleTraceWatch(studio);
            else if (action === "navigate") {
                studio.page = "overview";
                tracePageChanged(studio);
                syncTraceWatch(studio);
            } else studio.disconnect(false);
            const after = JSON.stringify(studio.traces);
            read.resolve(response(200, page("late")));
            await loading;
            expect(JSON.stringify(studio.traces)).toBe(after);
            expect(h.readTimers()).toHaveLength(0);
        }
    });

    it("failures keep the last snapshot, then stop until an explicit retry", async () => {
        const h = watching();
        const { studio } = h;
        studio.traces = page("retained");
        h.route = () => offline();
        syncTraceWatch(studio);
        const delays: number[] = [];
        while (h.readTimers().length) delays.push(await h.tick());

        expect(delays).toEqual([0, 2000, 5000, 15000, 30000]);
        expect(h.calls).toHaveLength(20);
        expect(ids(h)).toEqual(["retained"]);
        expect(studio.traceLive.phase).toBe("stopped");
        expect(studio.polls.has(traceWatchPoll)).toBe(false);
        expect(studio.traceLive.checkedAt).toBeNull();
        expect(traceLivePresentation(studio)).toMatchObject({
            title: "Updates stopped",
            action: "Retry updates",
            warning: true,
        });
        expect(JSON.stringify(traceLivePresentation(studio))).not.toContain(
            "PRIVATE",
        );
        syncTraceWatch(studio);
        expect(h.readTimers()).toHaveLength(0);

        h.route = async (path) =>
            path === "/v1/traces" ? response(200, page("new")) : h.normal(path);
        toggleTraceWatch(studio);
        expect(await h.tick()).toBe(0);
        expect(studio.traceLive.phase).toBe("current");
        expect(ids(h)).toEqual(["new"]);
    });

    it("success resets the failure backoff and access errors are not retried", async () => {
        const h = watching();
        const { studio } = h;
        const working = h.route;
        h.route = () => offline();
        syncTraceWatch(studio);
        await h.tick();
        expect(studio.traceLive.delay).toBe(2000);
        h.route = working;
        await h.tick();
        expect(studio.traceLive.phase).toBe("current");
        h.route = () => offline();
        await h.tick();
        expect(studio.traceLive.delay).toBe(2000);
        expect(traceLivePresentation(studio).detail).toContain(
            "Retrying in 2 seconds.",
        );

        h.route = async () => response(403, { detail: "PRIVATE-PERMISSION" });
        await h.tick();
        expect(h.readTimers()).toHaveLength(0);
        expect(ids(h)).toEqual(["new"]);
        expect(studio.connected).toBe(true);
        expect(studio.traceLive.phase).toBe("stopped");

        h.route = async () => response(401, { detail: "PRIVATE-AUTH" });
        toggleTraceWatch(studio);
        await h.tick();
        expect(studio.connected).toBe(false);
        expect(studio.connectionIssue).toBe(traceTokenRejected);
        expect(studio.traces.items).toEqual([]);
        expect(h.readTimers()).toHaveLength(0);
    });

    it("history keeps loaded rows and integrity errors until returning to the latest traces", async () => {
        const h = watching();
        const { studio } = h;
        syncTraceWatch(studio);
        await h.tick();
        studio.traces.next_cursor = 100;
        studio.traces.errors = [
            { id: "earlier-error", error: "Integrity check failed" },
        ];
        const latest = h.route;
        h.route = async (path, options) =>
            path === "/v1/traces?after=100"
                ? response(200, {
                      ...page("older"),
                      next_cursor: 200,
                      errors: [
                          {
                              id: "later-error",
                              error: "Integrity check failed",
                          },
                      ],
                  })
                : latest(path, options);

        await loadMoreTraces(studio);
        expect(h.readTimers()).toHaveLength(0);
        expect(studio.traceLive.history).toBe(true);
        expect(ids(h)).toEqual(["new", "older"]);
        expect(studio.traces.errors).toHaveLength(2);
        expect(studio.traces.next_cursor).toBe(200);
        expect(traceLivePresentation(studio)).toMatchObject({
            title: "Browsing older traces",
            action: "Back to latest",
        });

        traceWatchLifecycle(studio);
        // Returning to the tab keeps the person's place in history.
        expect(h.readTimers()).toHaveLength(0);
        toggleTraceWatch(studio);
        await h.tick();
        expect(ids(h)).toEqual(["new"]);
        expect(studio.traceLive.history).toBe(false);
        expect(h.readTimers()).toHaveLength(1);
    });

    it("an older history read cannot restore data after disconnect or a newer latest read", async () => {
        for (const action of ["disconnect", "latest"]) {
            const h = watching();
            const { studio } = h;
            studio.traces = { ...page("retained"), next_cursor: 100 };
            const older = deferred<Response>();
            const latest = h.route;
            h.route = (path, options) =>
                path.includes("?after=") ? older.wait() : latest(path, options);

            const old = loadMoreTraces(studio).catch(() => undefined);
            await until(() => older.requested);
            if (action === "disconnect") studio.disconnect(false);
            else await refreshTraceData(studio);
            const expected = JSON.stringify(studio.traces);
            older.resolve(response(200, page("obsolete")));
            await old;
            expect(JSON.stringify(studio.traces)).toBe(expected);
        }
    });

    it("does not load more without an older page and waits for the session", async () => {
        const h = watching();
        const { studio } = h;
        await loadMoreTraces(studio);
        expect(h.calls).toHaveLength(0);
        expect(studio.traceLive.history).toBe(false);

        studio.checkingSession = true;
        syncTraceWatch(studio);
        expect(h.readTimers()).toHaveLength(0);
        expect(traceLivePresentation(studio).title).toBe(
            "Checking for traces…",
        );
    });
    it("a failed workspace refresh records its trace read so the watch can resume", async () => {
        const h = watching();
        const { studio } = h;
        syncTraceWatch(studio);
        expect(await h.tick()).toBe(0);
        const retention = studio.traceRetention;
        const working = h.route;
        h.route = (path, options) =>
            path === "/v1/plans" ? offline() : working(path, options);

        await expect(studio.refresh()).rejects.toBeDefined();
        expect(studio.polls.has(traceWatchPoll)).toBe(false);
        // The live panel re-syncs the watch when this changes.
        expect(studio.traceRetention).not.toBe(retention);
        expect(ids(h)).toEqual(["new"]);
        expect(studio.traceLive.phase).toBe("current");

        syncTraceWatch(studio);
        expect(h.readTimers().map(([, timer]) => timer.delay)).toEqual([10000]);
        h.route = working;
        expect(await h.tick()).toBe(10000);
        expect(studio.traceLive.phase).toBe("current");
    });
});
