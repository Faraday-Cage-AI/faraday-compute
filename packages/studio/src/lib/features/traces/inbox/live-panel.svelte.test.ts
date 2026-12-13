import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    response,
} from "#lib/test/studio-harness.ts";
import { traceWatchPoll } from "../live.ts";
import LivePanel from "./live-panel.svelte";

afterEach(() => {
    vi.unstubAllGlobals();
});

const latest = {
    items: [
        {
            id: "latest",
            project: "demo",
            status: "metadata_only",
            body: { workflow: "test" },
        },
    ],
    errors: [],
    next_cursor: null,
};

it("resumes live updates on its own after a failed workspace refresh", async () => {
    const h = connectHarness(createHarness());
    const { studio } = h;
    studio.page = "traces";
    const working = (path: string) =>
        path === "/v1/traces" ? response(200, latest) : h.normal(path);
    h.route = async (path) => working(path);
    render(LivePanel, { context: studioContext(h.studio) });
    const status = page.getByRole("status");

    await expect.poll(() => h.readTimers().length).toBe(1);
    expect(await h.tick()).toBe(0);
    await expect.element(status).toHaveTextContent("Live updates");

    h.route = async (path) =>
        path === "/v1/plans"
            ? Promise.reject(new TypeError("PRIVATE-UPSTREAM"))
            : working(path);
    await studio.refreshWorkspace();

    await expect.poll(() => studio.polls.has(traceWatchPoll)).toBe(true);
    // The error notice has its own 12 second timer.
    const watch = h.readTimers().filter(([, timer]) => timer.delay === 10000);
    expect(watch).toHaveLength(1);
    await expect.element(status).toHaveTextContent("Live updates");
    const [[id, timer]] = watch;
    h.timers.delete(id);
    await timer.fn();
    expect(studio.traceLive.phase).toBe("current");
    expect(studio.polls.has(traceWatchPoll)).toBe(true);
});
