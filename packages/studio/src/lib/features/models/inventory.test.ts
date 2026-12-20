import { watchExports, exportPoll } from "./exports.ts";
import { afterEach, describe, expect, it, vi } from "vitest";
import { runTimer, writesOf } from "#lib/features/training/testing/fixtures.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    response,
    until,
    type Harness,
} from "#lib/test/studio-harness.ts";
import {
    activeModelSessions,
    canWatchModels,
    modelSearchDelay,
    modelSessionDelay,
    modelSessionPoll,
    modelSessionRetryDelay,
    refreshModelInventory,
    searchModelInventory,
    watchModelSessions,
} from "./inventory.ts";
import { modelSessionAction, modelSessionStatus } from "./session.ts";
import { trainedModel } from "./testing/fixtures.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const model = (id: string) => ({
    id: id.repeat(32),
    name: `Model ${id}`,
    source: {},
    access: { allowed: true },
    serving: { available: false },
});

describe("refreshModelInventory", () => {
    it("loads, appends without duplicates and keeps the list when a refresh fails", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        studio.modelInventory.query = " llama ";
        h.route = async (path) =>
            response(200, {
                items: path.includes("before=")
                    ? [model("a"), model("b")]
                    : [model("a")],
                errors: [],
                query: "llama",
                next_cursor: path.includes("before=") ? null : 7,
                checked_at: 1,
            });
        await refreshModelInventory(studio);
        expect(h.calls[0].path).toBe("/v1/trained-models?limit=50&query=llama");
        expect(studio.modelInventory.items.map((m) => m.name)).toEqual([
            "Model a",
        ]);
        await refreshModelInventory(studio, true);
        expect(h.calls[1].path).toBe(
            "/v1/trained-models?limit=50&query=llama&before=7",
        );
        expect(studio.modelInventory.items.map((m) => m.name)).toEqual([
            "Model a",
            "Model b",
        ]);
        expect(studio.modelInventory.next_cursor).toBeNull();
        await refreshModelInventory(studio, true);
        expect(h.calls).toHaveLength(2);

        h.route = async () => response(200, { items: [{ id: "bad" }] });
        await refreshModelInventory(studio);
        expect(studio.modelInventory.error).toBe(
            "Refresh failed. Showing the last saved list; open a model to check its current status.",
        );
        expect(studio.modelInventory.loading).toBe(false);
        expect(studio.modelInventory.items).toHaveLength(2);
    });

    it("reports an empty failed load and ignores a reply after disconnect", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        h.route = async () => response(500, {});
        await refreshModelInventory(studio);
        expect(studio.modelInventory.error).toBe(
            "Models could not be loaded. Refresh to try again.",
        );

        h.route = async () =>
            response(200, {
                items: [model("c")],
                errors: [],
                query: "",
                next_cursor: null,
            });
        const loading = refreshModelInventory(studio);
        studio.disconnect(false);
        await loading;
        expect(studio.modelInventory.items).toEqual([]);
        expect(studio.modelInventory.loading).toBe(false);
    });
});

const page = (
    items: unknown[],
    query = "",
    next_cursor: number | null = null,
) => ({ items, query, next_cursor, errors: [], checked_at: "now" });

/** A connected Studio on the Models page. */
function onModels() {
    const h = connectHarness(createHarness());
    h.studio.page = "models";
    return h;
}

const sessionTimer = (h: Harness) =>
    [...h.timers].find(
        ([, timer]) =>
            timer.delay === modelSessionDelay ||
            timer.delay === modelSessionRetryDelay,
    );

/** Runs the scheduled session status read. */
async function tick(h: Harness) {
    const entry = sessionTimer(h);
    if (!entry) throw new Error("No session read is scheduled");
    h.timers.delete(entry[0]);
    await entry[1].fn();
}

describe("searchModelInventory", () => {
    it("test_server_search_paginates_and_late_replies_cannot_replace_current_query", async () => {
        const h = onModels();
        const { studio } = h;
        const initialReply = deferred<Response>();
        h.route = () => initialReply.wait();
        const initial = refreshModelInventory(studio);
        searchModelInventory(studio, "older %_");
        initialReply.resolve(response(200, page([trainedModel()])));
        await initial;
        expect(studio.modelInventory.items).toEqual([]);
        expect(studio.modelInventory.loading).toBe(true);

        h.route = async (path) => {
            expect(path).toMatch(/query=older%20%25_/);
            return response(200, page([trainedModel("b")], "older %_", 80));
        };
        await runTimer(h.timers, modelSearchDelay);
        await until(() => !studio.modelInventory.loading);
        expect(studio.modelInventory.items[0].id).toBe("b".repeat(32));

        h.route = async (path) => {
            expect(path).toMatch(/before=80/);
            return response(200, page([trainedModel("c")], "older %_"));
        };
        await refreshModelInventory(studio, true);
        expect(studio.modelInventory.items).toHaveLength(2);
        expect(studio.modelInventory.next_cursor).toBeNull();

        const delayedReply = deferred<Response>();
        h.route = () => delayedReply.wait();
        const delayed = refreshModelInventory(studio);
        studio.disconnect(false);
        delayedReply.resolve(
            response(200, page([trainedModel("d")], "older %_")),
        );
        await delayed;
        expect(studio.modelInventory.items).toEqual([]);
        expect(writesOf(h.calls)).toHaveLength(0);
    });

    it("waits for typing to pause and reads only the latest query", async () => {
        const h = onModels();
        const { studio } = h;
        h.route = async (path) =>
            response(
                200,
                page([], decodeURIComponent(path.split("query=")[1])),
            );
        searchModelInventory(studio, "ll");
        searchModelInventory(studio, "llama");
        expect(h.calls).toHaveLength(0);
        await runTimer(h.timers, modelSearchDelay);
        await until(() => studio.modelInventory.loaded);
        expect(h.calls.map((call) => call.path)).toEqual([
            "/v1/trained-models?limit=50&query=llama",
        ]);
        expect([...h.timers.values()].map((t) => t.delay)).not.toContain(
            modelSearchDelay,
        );
    });
});

describe("watchModelSessions", () => {
    it("test_visible_session_refresh_keeps_pages_and_stops_when_hidden_or_finished", async () => {
        const h = onModels();
        const { studio } = h;
        const m = trainedModel("a");
        m.serving.session_id = "c".repeat(32);
        m.serving.session_phase = "candidate";
        const n = trainedModel("b");
        h.route = async () => response(200, page([n, m], "", 17));
        await refreshModelInventory(studio);
        const s = studio.modelInventory;
        expect(modelSessionStatus(s.items[1], null).label).toBe("Starting GPU");
        const first = s.items[0];

        vi.stubGlobal("document", { hidden: true });
        await tick(h);
        expect(h.calls).toHaveLength(1);
        expect(sessionTimer(h)).toBeUndefined();

        vi.stubGlobal("document", { hidden: false });
        watchModelSessions(studio);
        h.route = async (path) => {
            expect(path).toBe(`/v1/trained-models/${m.id}`);
            return response(200, {
                ...m,
                serving: {
                    ...m.serving,
                    session_phase: "serving",
                    available: true,
                    requests_remaining: 3,
                },
            });
        };
        await tick(h);
        expect(modelSessionAction(s.items[1], null)).toEqual({
            kind: "try",
            batch: 0,
        });
        expect(modelSessionStatus(s.items[1], null).detail).toBe("3 left");
        expect(s.next_cursor).toBe(17);
        expect(s.items).toHaveLength(2);
        expect(s.items[0]).toBe(first);

        h.route = async () => response(500, { detail: "internal" });
        await tick(h);
        expect(s.sessionError).toBe(true);
        expect(sessionTimer(h)?.[1].delay).toBe(modelSessionRetryDelay);

        h.route = async () => response(200, trainedModel("a"));
        await tick(h);
        expect(sessionTimer(h)).toBeUndefined();
        expect(s.sessionError).toBe(false);
        expect(modelSessionAction(s.items[1], null).kind).not.toBe("try");
        expect(writesOf(h.calls)).toHaveLength(0);
    });

    it("test_model_session_reply_cannot_replace_a_newer_list", async () => {
        const h = onModels();
        const { studio } = h;
        const m = trainedModel();
        m.serving.session_id = "b".repeat(32);
        h.route = async () => response(200, page([m]));
        await refreshModelInventory(studio);
        const reply = deferred<Response>();
        h.route = () => reply.wait();
        const entry = sessionTimer(h);
        if (!entry) throw new Error("No session read is scheduled");
        h.timers.delete(entry[0]);
        const pending = entry[1].fn();
        await until(() => reply.requested);
        h.route = async () => response(200, page([trainedModel("c")]));
        await refreshModelInventory(studio);
        reply.resolve(response(200, m));
        await pending;
        expect(studio.modelInventory.items.map((x) => x.id)).toEqual([
            "c".repeat(32),
        ]);
        expect(writesOf(h.calls)).toHaveLength(0);
    });

    it("pauses behind a detail view or form and on other pages", async () => {
        const h = onModels();
        const { studio } = h;
        const m = trainedModel();
        m.serving.session_id = "b".repeat(32);
        h.route = async () => response(200, page([m]));
        await refreshModelInventory(studio);
        expect(canWatchModels(studio)).toBe(true);
        expect(activeModelSessions(studio.modelInventory)).toHaveLength(1);
        studio.openDetail({ key: "x", title: "x", label: "x", view: "x" });
        expect(canWatchModels(studio)).toBe(false);
        await tick(h);
        expect(h.calls).toHaveLength(1);
        studio.closeDetail();
        watchModelSessions(studio);
        expect(sessionTimer(h)).toBeDefined();
        studio.pageChanged("training");
        expect(sessionTimer(h)).toBeUndefined();
        expect(studio.polls.has(modelSessionPoll)).toBe(false);
    });
});

it("keeps exact filters across pages and refuses unconfirmed operator responses", async () => {
    const h = onModels();
    const { studio } = h;
    const filters = { method: "dpo", base_model: "acme-2" };
    const first = deferred<Response>();
    h.route = () => first.wait();
    const earlier = refreshModelInventory(studio);
    searchModelInventory(studio, "", filters);
    first.resolve(response(200, page([trainedModel()])));
    await earlier;
    expect(studio.modelInventory.items).toEqual([]);
    h.route = async (path) => {
        expect(path).toContain("method=dpo&base_model=acme-2");
        return response(200, { ...page([trainedModel("b")], "", 34), filters });
    };
    await runTimer(h.timers, modelSearchDelay);
    await until(() => !studio.modelInventory.loading);
    expect(studio.modelInventory.items[0].id).toBe("b".repeat(32));
    h.route = async (path) => {
        expect(path).toContain("method=dpo&base_model=acme-2&before=34");
        return response(200, page([trainedModel("c")]));
    };
    await refreshModelInventory(studio, true);
    expect(studio.modelInventory.error).toContain("Refresh failed");
    expect(studio.modelInventory.items).toHaveLength(1);
    expect(studio.modelInventory.items[0].id).toBe("b".repeat(32));
    expect(writesOf(h.calls)).toEqual([]);
});

it("explains invalid registered names before querying the operator", async () => {
    const h = onModels();
    const before = h.calls.length;
    searchModelInventory(h.studio, "", { base_model: "vendor/model" });
    await runTimer(h.timers, modelSearchDelay);
    expect(h.studio.modelInventory.error).toContain(
        "registered base model name",
    );
    expect(h.studio.modelInventory.loading).toBe(false);
    expect(h.calls).toHaveLength(before);
});

describe("training from saved weights", () => {
    const id = "b".repeat(32);
    const run = (phase: string, revision = 2) => ({
        id,
        phase,
        revision,
        progress: {},
        compute: [],
        request: { weights_from: { run_id: "a".repeat(32) } },
    });
    it("updates the filtered list when training stops without creating a second job", async () => {
        const h = onModels();
        const { studio } = h,
            s = studio.modelInventory;
        s.query = "Model b";
        s.awaiting = [id];
        let stopped = false;
        h.route = async (path) =>
            path.startsWith("/v1/managed-runs/")
                ? response(
                      200,
                      run(stopped ? "stopped" : "training", stopped ? 3 : 2),
                  )
                : response(200, page([model("b")], s.query));
        watchExports(studio);
        await runTimer(h.timers, 250);
        expect(s.awaiting).toEqual([id]);
        expect(studio.managed.items[0].phase).toBe("training");
        stopped = true;
        await runTimer(h.timers, modelSessionDelay);
        expect(s.awaiting).toEqual([]);
        expect(s.items[0].id).toBe(id);
        expect(h.calls.at(-1)?.path).toBe(
            "/v1/trained-models?limit=50&query=Model%20b",
        );
        expect(writesOf(h.calls)).toEqual([]);
        expect(studio.polls.has(exportPoll)).toBe(false);
    });
    it("keeps the completed run until the model list refresh succeeds", async () => {
        const h = onModels();
        const { studio } = h,
            s = studio.modelInventory;
        s.awaiting = [id];
        let reads = 0;
        h.route = async (path) => {
            if (path.startsWith("/v1/managed-runs/"))
                return response(200, run("stopped"));
            reads++;
            return reads === 1
                ? response(503, {})
                : response(200, page([model("b")]));
        };
        watchExports(studio);
        await runTimer(h.timers, 250);
        expect(s.error).toBeTruthy();
        expect(s.awaiting).toEqual([id]);
        expect(studio.polls.has(exportPoll)).toBe(true);
        await runTimer(h.timers, modelSessionRetryDelay);
        expect(s.error).toBe("");
        expect(s.awaiting).toEqual([]);
        expect(s.items[0].id).toBe(id);
        expect(studio.polls.has(exportPoll)).toBe(false);
        expect(reads).toBe(2);
        expect(writesOf(h.calls)).toEqual([]);
    });

    it("retries with current filters if search supersedes the final read", async () => {
        const h = onModels();
        const { studio } = h,
            s = studio.modelInventory;
        s.awaiting = [id];
        const slow = deferred<Response>();
        h.route = async (path) => {
            if (path.startsWith("/v1/managed-runs/"))
                return response(200, run("stopped"));
            if (path.includes("query=other"))
                return response(200, page([], "other"));
            return slow.wait();
        };
        watchExports(studio);
        const checking = runTimer(h.timers, 250);
        await until(() => s.loading);
        searchModelInventory(studio, "other");
        slow.resolve(response(200, page([model("b")])));
        await checking;
        expect(s.awaiting).toEqual([id]);
        await runTimer(h.timers, modelSearchDelay);
        await until(() => !s.loading);
        await runTimer(h.timers, modelSessionRetryDelay);
        expect(s.awaiting).toEqual([]);
        expect(s.items).toEqual([]);
        expect(s.query).toBe("other");
        expect(studio.polls.has(exportPoll)).toBe(false);
        expect(writesOf(h.calls)).toEqual([]);
    });

    it("discards another run's response and stops reading when the workspace changes", async () => {
        const h = onModels(),
            { studio } = h;
        studio.modelInventory.awaiting = [id];
        h.route = async () =>
            response(200, { ...run("stopped"), id: "f".repeat(32) });
        watchExports(studio);
        await runTimer(h.timers, 250);
        expect(studio.modelInventory.trainingError).toBe(true);
        expect(studio.modelInventory.awaiting).toEqual([id]);
        h.route = async () => {
            studio.disconnect(false);
            return response(200, run("stopped"));
        };
        await runTimer(h.timers, modelSessionRetryDelay);
        expect(studio.modelInventory.items).toEqual([]);
        expect(studio.modelInventory.awaiting).toEqual([]);
        expect(studio.polls.has(exportPoll)).toBe(false);
    });
});
