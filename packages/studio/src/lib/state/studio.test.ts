import { afterEach, describe, expect, it, vi } from "vitest";
import type { Workspace } from "#lib/features/data/types.ts";
import { managedPoll } from "#lib/features/training/managed.ts";
import { traceWatchPoll } from "#lib/features/traces/live.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    failure,
    response,
    type Harness,
    until,
} from "#lib/test/studio-harness.ts";
import { Studio } from "./studio.svelte.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const run = () => 1000;
const workflowPages = [
    "data",
    "environments",
    "training",
    "models",
    "evals",
    "inference",
] as const;
const linkedPages = ["budgets", "billing", ...workflowPages] as const;

function startPolls(h: Harness) {
    const { polls } = h.studio;
    polls.start(managedPoll, { scope: "page", delay: 2500, run });
    polls.start(traceWatchPoll, { scope: "page", delay: 0, run });
    polls.start("environment.report", { scope: "detail", delay: 1000, run });
    polls.start("inference.recovery", { scope: "detail", delay: 1000, run });
    polls.start("deployment.status", { scope: "page", delay: 1000, run });
    polls.start("connection.heartbeat", {
        scope: "connection",
        delay: 1000,
        run,
    });
}

const pollKeys = [
    managedPoll,
    traceWatchPoll,
    "environment.report",
    "inference.recovery",
    "deployment.status",
    "connection.heartbeat",
];

describe("Studio", () => {
    it("starts as an unconnected workspace that is checking the company session", () => {
        const studio = new Studio({
            timers: createHarness().studio.env.timers,
        });
        expect(studio.checkingSession).toBe(true);
        expect(studio.connected).toBe(false);
        expect(studio.page).toBe("overview");
        expect(studio.dataTab).toBe("snapshots");
        expect(studio.reviewTab).toBe("corrections");
        expect(studio.traces).toEqual({ items: [], next_cursor: null });
        expect(studio.inference.pending).toBe(false);
        expect(studio.notice.visible).toBe(false);
    });

    it.each(["budgets", "billing"] as const)(
        "opens %s only after the named workspace accepts the session",
        async (page) => {
            const h = createHarness();
            const space = "ws-0123012301230123";
            const prefix = "/w/" + space;
            vi.stubGlobal("location", { search: "?workspace=" + space });
            h.studio.pageChanged(page);
            h.route = async (path) => {
                if (path === prefix + "/v1/session")
                    return response(200, { ...h.session, tenant: space });
                if (path === prefix + "/v1/data/workspace")
                    return response(200, {
                        tenant: space,
                        errors: [],
                        artifacts: [],
                    });
                return h.normal(path.slice(prefix.length));
            };
            await h.studio.start();
            expect(h.calls[0].path).toBe(prefix + "/v1/session");
            expect(h.studio.workspace?.tenant).toBe(space);
            expect(h.studio.updated).not.toBeNull();
            expect(h.calls.map(({ path }) => path)).toEqual([
                prefix + "/v1/session",
                prefix + "/v1/data/workspace",
            ]);
        },
    );

    it.each(workflowPages)(
        "loads %s in the linked workspace before reading any records",
        async (page) => {
            const h = createHarness();
            const space = "ws-0123012301230123";
            const prefix = "/w/" + space;
            h.storage.set("faraday.studio.workspace", "ws-1010101010101010");
            vi.stubGlobal("location", { search: "?workspace=" + space });
            h.studio.pageChanged(page);
            h.route = async (path) => {
                if (path === prefix + "/v1/session")
                    return response(200, { ...h.session, tenant: space });
                if (path === prefix + "/v1/data/workspace")
                    return response(200, {
                        tenant: space,
                        errors: [],
                        artifacts: [],
                    });
                return h.normal(path.slice(prefix.length));
            };
            await h.studio.start();
            expect(h.studio.workspace?.tenant).toBe(space);
            expect(h.calls[0].path).toBe(prefix + "/v1/session");
            expect(h.calls.map((c) => c.path)).toContain(
                prefix + "/v1/managed-runs/catalog",
            );
            expect(
                h.calls
                    .filter((c) => c.path.includes("/v1/"))
                    .every((c) => c.path.startsWith(prefix + "/")),
            ).toBe(true);
        },
    );

    it.each(linkedPages)(
        "never reads Home after denied access to a %s link",
        async (page) => {
            const h = createHarness();
            const space = "ws-0123012301230123";
            vi.stubGlobal("location", { search: "?workspace=" + space });
            h.studio.pageChanged(page);
            h.route = async () => response(403, {});
            await h.studio.start();
            expect(h.calls.map(({ path }) => path)).toEqual([
                "/w/" + space + "/v1/session",
            ]);
            expect(h.studio.workspace).toBeNull();
            expect(h.studio.sessionIssue).toContain("cannot open");
        },
    );

    it.each(linkedPages)(
        "rejects invalid %s links before loading data",
        async (page) => {
            for (const search of [
                "?workspace=../admin",
                "?workspace=home&workspace=home",
                "?workspace=ws-0123012301230123&invite=" + "b".repeat(32),
            ]) {
                const h = createHarness();
                vi.stubGlobal("location", { search });
                h.studio.pageChanged(page);
                await h.studio.start();
                await h.studio.gateAction("connection-retry");
                expect(h.studio.requireConnection()).toBe(false);
                expect(h.calls).toHaveLength(0);
                expect(h.studio.connectionIssue).toContain(
                    "Invalid workspace link",
                );
                await h.studio.gateAction("open-studio");
                expect(h.assigned).toEqual(["/studio/"]);
            }
        },
    );

    it.each(linkedPages)(
        "respects an explicit Home %s link over a previous named workspace",
        async (page) => {
            const h = createHarness();
            h.storage.set("faraday.studio.workspace", "ws-0123012301230123");
            vi.stubGlobal("location", { search: "?workspace=home" });
            h.studio.pageChanged(page);
            await h.studio.start();
            expect(h.calls[0].path).toBe("/v1/session");
            expect(h.studio.workspace?.tenant).toBe("synthetic");
        },
    );

    it("rejects a named session mismatch before requesting workspace records", async () => {
        const h = createHarness();
        const space = "ws-0123012301230123";
        vi.stubGlobal("location", { search: "?workspace=" + space });
        h.studio.pageChanged("data");
        h.route = async () => response(200, h.session);
        await h.studio.start();
        expect(h.calls.map((c) => c.path)).toEqual([
            "/w/" + space + "/v1/session",
        ]);
        expect(h.studio.workspace).toBeNull();
        expect(h.studio.session).toBeNull();
        expect(h.studio.sessionIssue).toContain("account or workspace changed");
    });

    it("blocks Home records if the company session belongs to another tenant", async () => {
        const h = createHarness();
        vi.stubGlobal("location", { search: "?workspace=home" });
        h.studio.pageChanged("inference");
        h.route = async (path) =>
            path === "/v1/data/workspace"
                ? response(200, { tenant: "other", artifacts: [], errors: [] })
                : h.normal(path);
        await h.studio.start();
        expect(h.studio.workspace).toBeNull();
        expect(h.studio.connectionIssue).toContain("Could not open");
    });

    it("keeps both account pages usable without reports and waits for records before showing training", async () => {
        const h = createHarness();
        const { studio } = h;
        const reports = deferred<Response>();
        h.route = (path) =>
            path === "/v1/learning/reports" ? reports.wait() : h.normal(path);
        studio.pageChanged("billing");
        await studio.start();
        studio.pageChanged("budgets");
        expect(studio.canShowRecords("budgets")).toBe(true);
        expect(studio.canShowRecords("billing")).toBe(true);
        expect(studio.canShowRecords("training")).toBe(false);
        expect(reports.requested).toBe(false);
        studio.pageChanged("training");
        await until(() => reports.requested);
        expect(studio.checkingSession).toBe(true);
        expect(studio.canShowRecords("training")).toBe(false);
        reports.resolve(response(200, []));
        await until(() => !studio.checkingSession);
        expect(studio.connectionIssue).toBe("");
        expect(studio.canShowRecords("training")).toBe(true);
        expect(studio.updated).not.toBeNull();
    });

    it("keeps failed workspace reads behind the gate until a retry succeeds", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.pageChanged("budgets");
        await studio.start();
        h.route = (path) =>
            path === "/v1/learning/reports"
                ? response(400, {})
                : h.normal(path);
        studio.pageChanged("overview");
        await until(() => !studio.checkingSession);
        expect(studio.connectionIssue).toContain("Could not open");
        expect(studio.canShowRecords("overview")).toBe(false);
        expect(studio.canShowRecords("billing")).toBe(true);
        h.route = h.normal;
        await studio.gateAction("connection-retry");
        expect(studio.canShowRecords("overview")).toBe(true);
        expect(studio.connectionIssue).toBe("");
    });

    it("does not let a late budget link publish a partial workspace on another page", async () => {
        const h = createHarness();
        const workspace = deferred<Response>();
        h.route = (path) =>
            path === "/v1/data/workspace" ? workspace.wait() : h.normal(path);
        h.studio.pageChanged("budgets");
        const opening = h.studio.start();
        await until(() => workspace.requested);
        h.studio.pageChanged("overview");
        workspace.resolve(h.normal("/v1/data/workspace"));
        await opening;
        expect(h.studio.accountOnly).toBe(false);
        expect(h.studio.updated).not.toBeNull();
        expect(h.calls.some((c) => c.path === "/v1/training-drafts")).toBe(
            true,
        );
    });

    it("rejects a different workspace on a direct billing visit and drops limited access on sign-out", async () => {
        const h = createHarness();
        const { studio } = h;
        h.route = (path) =>
            path === "/v1/data/workspace"
                ? response(200, {
                      tenant: "unexpected",
                      workspace_role: "admin",
                  })
                : h.normal(path);
        studio.pageChanged("billing");
        await studio.start();
        expect(studio.workspace).toBeNull();
        expect(studio.connectionIssue).toContain("Could not open");
        h.route = h.normal;
        await studio.gateAction("connection-retry");
        expect(studio.accountOnly).toBe(true);
        h.route = (path) =>
            path === "/v1/data/workspace"
                ? response(200, { tenant: "unexpected" })
                : h.normal(path);
        await studio.connectCompanySession();
        expect(studio.canShowRecords("overview")).toBe(false);
        expect(studio.workspace?.tenant).toBe(h.session.tenant);
        expect(studio.connectionIssue).toContain("Could not open");
        studio.disconnect(false);
        expect(studio.workspace).toBeNull();
        expect(studio.accountOnly).toBe(false);
    });

    it("downloads files and announces each export", async () => {
        const h = createHarness();

        h.studio.saveJson({ a: 1 }, "targets.json", { newline: true });
        h.studio.saveJson([1], "report.json");
        h.studio.saveBlob(new Blob(["zip"]), "inputs.zip");

        expect(h.downloads.map((file) => file.filename)).toEqual([
            "targets.json",
            "report.json",
            "inputs.zip",
        ]);
        expect(h.downloads[0].blob.type).toBe("application/json");
        expect(await h.downloads[0].blob.text()).toBe('{\n  "a": 1\n}\n');
        expect(await h.downloads[1].blob.text()).toBe("[\n  1\n]");
        expect(h.studio.notice).toEqual({
            message: "Export prepared: inputs.zip",
            error: false,
            visible: true,
        });
    });

    it("keeps feature state for one connection and drops it on disconnect", () => {
        const { studio } = createHarness();
        const cache = () => ({ items: [] as string[] });
        const first = studio.connectionState("test.cache", cache);
        first.items.push("kept");
        expect(studio.connectionState("test.cache", cache)).toBe(first);
        expect(studio.connectionState("test.other", cache)).not.toBe(first);

        studio.disconnect(false);
        expect(studio.connectionState("test.cache", cache).items).toEqual([]);
    });

    it("start opens the workspace from the company session", async () => {
        const h = createHarness();
        await h.studio.start();
        expect(h.calls[0].path).toBe("/v1/session");
        expect(h.calls[0].options).toMatchObject({
            headers: { "X-Requested-With": "XMLHttpRequest" },
            credentials: "same-origin",
            cache: "no-store",
            redirect: "error",
        });
        expect(h.studio.workspace?.tenant).toBe("synthetic");
        expect(h.studio.updated).toBeTypeOf("number");
        expect(h.studio.schemas).toEqual({});
        expect(h.calls.filter((c) => c.path === "/openapi.json")).toHaveLength(
            1,
        );
        expect(h.sessionTimers()[0].delay).toBeGreaterThan(3590000);
        expect(h.sessionTimers()[0].delay).toBeLessThanOrEqual(3600000);
    });

    it("rejects an unexpected session response without retrying", async () => {
        const h = createHarness();
        h.route = async () => response(200, { ...h.session, role: "viewer" });
        await h.studio.connectCompanySession();
        expect(h.studio.connectionIssue).toBe(
            "Could not open your workspace. Retry the connection, or reload the page to check company sign-in. No work was submitted.",
        );
        expect(h.studio.session).toBeNull();
        expect(h.readTimers()).toHaveLength(0);
    });

    it("caps the expiry timer and treats an expired session as ended", async () => {
        const h = createHarness();
        const far = { ...h.session, expires_at: 2 ** 40 };
        h.route = async (path) =>
            path === "/v1/session" ? response(200, far) : h.normal(path);
        await h.studio.connectCompanySession();
        expect(h.sessionTimers().map((t) => t.delay)).toEqual([2147483647]);

        const g = createHarness();
        g.route = async () =>
            response(200, { ...g.session, expires_at: 1_000_000 });
        await g.studio.connectCompanySession();
        expect(g.studio.sessionIssue).toBe(
            "Your company session ended. Sign in to return to your saved work.",
        );
        expect(g.reloads).toBe(0);
        expect(g.calls).toHaveLength(1);
    });

    it("pageChanged stops page and detail work, resets the view and keeps connection polls", () => {
        const h = createHarness();
        const { studio } = h;
        startPolls(h);
        studio.selected = { type: "managed-run", id: "a" };
        studio.filter = "query";
        studio.openDetail({
            key: "run:a",
            title: "Run",
            label: "SFT",
            view: "managed-run",
        });
        Object.assign(studio.traceLive, {
            history: true,
            needsCheck: false,
            phase: "retrying",
            delay: 2000,
        });
        startPolls(h);
        const generation = studio.viewGeneration;

        studio.pageChanged("training");
        expect(studio.page).toBe("training");
        expect(studio.selected).toBeNull();
        expect(studio.filter).toBe("");
        expect(studio.detail).toBeNull();
        expect(studio.viewGeneration).toBeGreaterThan(generation);
        expect(studio.traceLive).toMatchObject({
            history: false,
            needsCheck: true,
            phase: "idle",
            delay: null,
        });
        expect(pollKeys.map((key) => studio.polls.has(key))).toEqual([
            false,
            false,
            false,
            false,
            false,
            true,
        ]);
        expect(h.calls).toHaveLength(0);
    });

    it("pageChanged to developer tools refreshes traces while connected", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.pageChanged("developer");
        expect(h.calls).toHaveLength(0);

        studio.token = "t";
        studio.pageChanged("developer");
        expect(h.calls.map((c) => c.path).sort()).toEqual([
            "/v1/inference/trace-delivery",
            "/v1/trace-credentials",
            "/v1/traces",
            "/v1/traces/retention",
        ]);
        await vi.waitFor(() => expect(studio.traceLive.phase).toBe("current"));

        h.route = async () => response(500, {});
        studio.pageChanged("developer");
        await vi.waitFor(() =>
            expect(studio.notice).toEqual({
                message: "Trace refresh failed. Try refreshing again.",
                error: true,
                visible: true,
            }),
        );
    });

    it("openDetail and closeDetail stop detail polls and bump the view generation", () => {
        const h = createHarness();
        const { studio } = h;
        startPolls(h);
        const before = studio.viewGeneration;
        studio.openDetail({
            key: "run:a",
            title: "Run",
            label: "SFT",
            view: "managed-run",
            params: { id: "a" },
        });
        expect(studio.detail).toEqual({
            key: "run:a",
            title: "Run",
            label: "SFT",
            view: "managed-run",
            params: { id: "a" },
        });
        expect(studio.viewGeneration).toBe(before + 1);
        expect(pollKeys.map((key) => studio.polls.has(key))).toEqual([
            false,
            false,
            false,
            false,
            true,
            true,
        ]);

        studio.polls.start(managedPoll, { scope: "detail", delay: 2500, run });
        studio.polls.start("environment.report", {
            scope: "detail",
            delay: 1000,
            run,
        });
        studio.closeDetail();
        expect(studio.detail).toBeNull();
        expect(studio.viewGeneration).toBe(before + 2);
        expect(studio.polls.has(managedPoll)).toBe(false);
        expect(studio.polls.has("environment.report")).toBe(false);
        expect(studio.polls.has("deployment.status")).toBe(true);
    });

    it("retitleDetail renames only the detail that is still open", () => {
        const { studio } = createHarness();
        studio.openDetail({
            key: "learning-draft:a",
            title: "Learning draft",
            label: "Learning draft",
            view: "learning-draft",
            params: { id: "a" },
        });
        const generation = studio.viewGeneration;
        const params = studio.detail?.params;

        studio.retitleDetail("learning-draft:a", "Support SFT");
        expect(studio.detail).toMatchObject({
            title: "Support SFT",
            label: "Learning draft",
        });
        studio.retitleDetail("learning-draft:a", "Support SFT", "Revision 2");
        expect(studio.detail?.label).toBe("Revision 2");
        expect(studio.detail?.params).toBe(params);
        expect(studio.viewGeneration).toBe(generation);

        studio.retitleDetail("learning-draft:b", "Other");
        expect(studio.detail?.title).toBe("Support SFT");
        studio.closeDetail();
        studio.retitleDetail("learning-draft:a", "Late");
        expect(studio.detail).toBeNull();
    });

    it("disconnect stops every poll, aborts a stream, resets records and bumps the epoch", async () => {
        const h = createHarness();
        const { studio } = h;
        await studio.start();
        startPolls(h);
        studio.selected = { type: "x" };
        studio.managed.items = [{ id: "run" }];
        studio.inference.messages = [{ role: "user", content: "hi" }];
        studio.connectDialogOpen = true;
        studio.openDetail({ key: "k", title: "t", label: "l", view: "v" });
        const epoch = studio.epoch;
        const generation = studio.viewGeneration;
        const managed = studio.managed;

        studio.disconnect(false);
        expect(h.controllerAborts).toBe(1);
        expect(pollKeys.some((key) => studio.polls.has(key))).toBe(false);
        expect(studio.epoch).toBe(epoch + 1);
        expect(studio.viewGeneration).toBeGreaterThan(generation);
        expect(studio.session).toBeNull();
        expect(studio.workspace).toBeNull();
        expect(studio.selected).toBeNull();
        expect(studio.updated).toBeNull();
        expect(studio.schemas).toEqual({});
        expect(studio.managed).not.toBe(managed);
        expect(studio.managed.items).toEqual([]);
        expect(studio.inference.messages).toEqual([]);
        expect(studio.inference.controller).toBeNull();
        expect(studio.detail).toBeNull();
        expect(studio.connectDialogOpen).toBe(false);
        expect(studio.checkingSession).toBe(false);
        expect(h.sessionTimers()).toHaveLength(0);
        expect(studio.notice.visible).toBe(false);
        expect(h.timers.size).toBe(0);

        studio.token = "t";
        studio.disconnect();
        expect(studio.token).toBe("");
        expect(studio.notice).toEqual({
            message: "Disconnected. Token and loaded records cleared.",
            error: false,
            visible: true,
        });
    });

    it("connectWithToken loads the workspace, closes the dialog and announces it", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.connectionIssue = "old";
        studio.sessionIssue = "old";
        studio.connectDialogOpen = true;
        await studio.connectWithToken("synthetic-token");
        expect(studio.token).toBe("synthetic-token");
        expect(studio.session).toBeNull();
        expect(studio.connectionIssue).toBe("");
        expect(studio.sessionIssue).toBe("");
        expect(studio.workspace?.tenant).toBe("synthetic");
        expect(studio.connectDialogOpen).toBe(false);
        expect(studio.notice.message).toBe("Connected.");
        expect(
            h.calls.every(
                (c) =>
                    c.options.headers.Authorization ===
                    "Bearer synthetic-token",
            ),
        ).toBe(true);
    });

    it("connectWithToken clears a rejected token and rethrows", async () => {
        const h = createHarness();
        const { studio } = h;
        await studio.start();
        studio.connectDialogOpen = true;
        const epoch = studio.epoch;
        h.route = async () => response(401, {});
        studio.session = null;
        const error = await failure(studio.connectWithToken("wrong"));
        expect(error.message).toBe(
            "Token not accepted. Check the token for this instance.",
        );
        expect(studio.token).toBe("");
        expect(studio.epoch).toBe(epoch + 1);
        expect(studio.connectDialogOpen).toBe(true);
        expect(h.sessionTimers()).toHaveLength(0);
    });

    it("requireConnection guides each unconnected state", async () => {
        const h = createHarness();
        const { studio } = h;
        expect(studio.requireConnection()).toBe(false);
        expect(studio.notice.message).toBe(
            "Opening your workspace. Only saved state is being checked.",
        );
        expect(h.calls).toHaveLength(0);

        studio.checkingSession = false;
        studio.connectionIssue = "Workspace temporarily unavailable.";
        expect(studio.requireConnection()).toBe(false);
        expect(h.calls.map((c) => c.path)).toEqual(["/v1/session"]);
        await vi.waitFor(() => expect(studio.checkingSession).toBe(false));
        expect(studio.workspace?.tenant).toBe("synthetic");
        expect(studio.requireConnection()).toBe(true);

        studio.disconnect(false);
        studio.sessionIssue = "Your company session ended.";
        expect(studio.requireConnection()).toBe(false);
        expect(h.reloads).toBe(1);

        studio.sessionIssue = "";
        expect(studio.requireConnection()).toBe(false);
        expect(studio.connectDialogOpen).toBe(true);
    });

    it("gateAction connects, retries or reloads", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.checkingSession = false;
        await studio.gateAction("connect");
        expect(studio.connectDialogOpen).toBe(true);
        await studio.gateAction("connection-reload");
        expect(h.reloads).toBe(1);
        await studio.gateAction("connection-retry");
        expect(studio.workspace?.tenant).toBe("synthetic");
    });

    it("refreshWorkspace announces success or the failure", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.checkingSession = false;
        studio.token = "t";
        await studio.refreshWorkspace();
        expect(studio.notice).toMatchObject({
            message: "Workspace refreshed.",
            error: false,
        });
        h.route = async (path) =>
            path === "/v1/plans"
                ? response(400, { detail: "Bad plans" })
                : h.normal(path);
        await studio.refreshWorkspace();
        expect(studio.notice).toMatchObject({
            message: "Bad plans",
            error: true,
        });
    });

    it("ends a hosted AWS session at its own sign-out route", async () => {
        const h = createHarness();
        await h.studio.start();
        h.studio.session = { ...h.session, method: "cognito" };
        h.studio.signOut();
        expect(h.assigned).toEqual(["/sign-out"]);
        expect(h.studio.session).toBeNull();
    });

    it("signOut clears the workspace silently, then leaves through Access logout", async () => {
        const h = createHarness();
        const { studio } = h;
        await studio.start();
        studio.signOut();
        expect(studio.session).toBeNull();
        expect(studio.workspace).toBeNull();
        expect(studio.notice.visible).toBe(false);
        expect(h.assigned).toEqual(["/cdn-cgi/access/logout"]);
    });

    it("notices hide after 6.5 seconds, or 12 seconds for errors", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.notify("Saved.");
        expect(studio.notice).toEqual({
            message: "Saved.",
            error: false,
            visible: true,
        });
        expect([...h.timers.values()].map((t) => t.delay)).toEqual([6500]);
        studio.notify("Failed.", true);
        expect([...h.timers.values()].map((t) => t.delay)).toEqual([12000]);
        expect(studio.notice.visible).toBe(true);
        expect(await h.tick()).toBe(12000);
        expect(studio.notice).toEqual({
            message: "Failed.",
            error: true,
            visible: false,
        });
    });

    it("trackForm counts open forms once per form and bumps the view generation", () => {
        const { studio } = createHarness();
        const before = studio.viewGeneration;
        const first = studio.trackForm();
        const second = studio.trackForm();
        expect(studio.openForms).toBe(2);
        expect(studio.viewGeneration).toBe(before + 2);
        first();
        first();
        expect(studio.openForms).toBe(1);
        second();
        expect(studio.openForms).toBe(0);
    });

    it("openForm shows a form only when connected and closeForm closes only the named form", () => {
        const h = createHarness();
        const { studio } = h;
        studio.checkingSession = false;
        const first = { title: "Create plan", fields: [], onSubmit: () => {} };
        expect(studio.openForm(first)).toBe(false);
        expect(studio.form).toBeNull();
        expect(studio.connectDialogOpen).toBe(true);

        connectHarness(h);
        const before = studio.viewGeneration;
        expect(studio.openForm(first)).toBe(true);
        expect(studio.form).toBe(first);
        expect(studio.viewGeneration).toBe(before + 1);

        const second = { ...first, title: "Approve plan" };
        expect(studio.openForm(second)).toBe(true);
        studio.closeForm(first);
        expect(studio.form).toBe(second);
        studio.closeForm();
        expect(studio.form).toBeNull();
    });

    it("openForm pauses managed and trace polls but keeps detail polls, and disconnect closes the form", () => {
        const h = connectHarness(createHarness());
        const { studio } = h;
        startPolls(h);
        studio.openForm({ title: "Stop run", fields: [], onSubmit: () => {} });
        expect(pollKeys.map((key) => studio.polls.has(key))).toEqual([
            false,
            false,
            true,
            true,
            true,
            true,
        ]);

        studio.disconnect(false);
        expect(studio.form).toBeNull();
    });
    it("refresh reads the OpenAPI schema only until it is loaded", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        h.route = async (path) =>
            path === "/openapi.json"
                ? response(200, {
                      components: { schemas: { Plan: {} } },
                      paths: { "/v1/plans": {} },
                  })
                : h.normal(path);
        await studio.refresh();
        expect(studio.schemas).toEqual({ Plan: {} });
        expect(studio.apiPaths).toEqual({ "/v1/plans": {} });
        expect(h.calls).toHaveLength(24);
        await studio.refresh();
        expect(h.calls.filter((c) => c.path === "/openapi.json")).toHaveLength(
            1,
        );
        expect(studio.managed.error).toBe(
            "Training runs could not be loaded. Showing the last saved state.",
        );
    });

    it("refresh keeps going without the environment worker and loads models on the models page", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        studio.page = "models";
        h.route = async (path) =>
            path === "/v1/environments/worker"
                ? response(500, {})
                : path.startsWith("/v1/trained-models")
                  ? response(200, {
                        items: [],
                        errors: [],
                        query: "",
                        next_cursor: null,
                        checked_at: 1,
                    })
                  : h.normal(path);
        await studio.refresh();
        expect(studio.environmentWorker).toBeNull();
        expect(studio.modelInventory).toMatchObject({
            loaded: true,
            loading: false,
            checked_at: 1,
        });
        expect(h.calls.at(-1)?.path).toBe("/v1/trained-models?limit=50&query=");
    });

    it("a failed refresh records the usage error and the retention it read", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        studio.workspace = { tenant: "kept", errors: [] } as Workspace;
        h.route = async (path) =>
            path === "/v1/learning/reports"
                ? response(503, {})
                : path === "/v1/traces/retention"
                  ? response(200, {
                        state: "healthy",
                        inbox: 1,
                        last_cleanup: null,
                    })
                  : h.normal(path);
        const error = await failure(studio.refresh());
        expect(error.retryableRead).toBe(true);
        expect(studio.inference.usageError).toBe(
            "Usage could not be updated. Refresh usage before sending another request.",
        );
        expect(studio.traceRetention).toEqual({
            state: "healthy",
            inbox: 1,
            last_cleanup: null,
        });
        expect(studio.workspace?.tenant).toBe("kept");
    });

    it("a refresh rejects an invalid trace page as a retryable read", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        h.route = async (path) =>
            path === "/v1/traces"
                ? response(200, {
                      items: [{ id: 1 }],
                      errors: [],
                      next_cursor: null,
                  })
                : h.normal(path);
        const error = await failure(studio.refresh());
        expect(error.retryableRead).toBe(true);
        expect(error.message).toBe(
            "Could not reach this instance. Check the connection and try again.",
        );
    });

    it("a reply after disconnect leaves the cleared state alone", async () => {
        const h = createHarness();
        const { studio } = h;
        studio.token = "t";
        const workspace = deferred<Response>();
        h.route = (path) =>
            path === "/v1/data/workspace" ? workspace.wait() : h.normal(path);
        const refreshing = studio.refresh();
        studio.disconnect(false);
        workspace.resolve(h.normal("/v1/data/workspace"));
        await failure(refreshing);
        expect(studio.workspace).toBeNull();
        expect(studio.updated).toBeNull();
    });
});

it("opens a private checkpoint in its named project before reading records", async () => {
    const h = createHarness(),
        space = "ws-0123012301230123",
        prefix = "/w/" + space;
    vi.stubGlobal("location", {
        search: "?workspace=" + space + "&checkpoint=" + "a".repeat(32),
    });
    h.studio.pageChanged("models");
    h.route = (path) => {
        if (path === prefix + "/v1/session")
            return response(200, { ...h.session, tenant: space });
        if (path === prefix + "/v1/data/workspace")
            return response(200, { tenant: space, errors: [], artifacts: [] });
        return h.normal(path.slice(prefix.length));
    };
    await h.studio.start();
    expect(h.calls[0].path).toBe(prefix + "/v1/session");
    expect(h.studio.workspace?.tenant).toBe(space);
});
it("never falls back to Home for an ambiguous checkpoint link", async () => {
    const base = "?checkpoint=" + "a".repeat(32),
        target = "&workspace=ws-0123012301230123";
    for (const search of [
        base,
        base + "&workspace=home",
        base + target + target,
        base + target + "&invite=untrusted",
        base + target + "&checkpoint=123",
    ]) {
        const h = createHarness();
        vi.stubGlobal("location", { search });
        h.studio.pageChanged("models");
        await h.studio.start();
        expect(h.studio.connectionIssue).toContain("Invalid checkpoint link");
        await h.studio.gateAction("connection-retry");
        expect(h.calls).toHaveLength(0);
    }
});
