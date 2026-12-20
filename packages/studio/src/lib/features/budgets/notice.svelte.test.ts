import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { tick } from "svelte";
import { render } from "vitest-browser-svelte";
import {
    companySession,
    connectHarness,
    createHarness,
    deferred,
    response,
    until,
} from "#lib/test/studio-harness.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Workspace } from "#lib/features/data/types.ts";
import Notice from "./notice.svelte";
import "../../../routes/layout.css";

const project = {
    status: "near",
    available_usd: "0.340000",
    project: "training",
    next_reset: "2027-01-01",
} as const;
const review = () => page.getByRole("link", { name: "Review budget" });

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});
function show(workspace: Partial<Workspace> = {}) {
    const h = connectHarness(createHarness(), {
        workspace_role: "admin",
        ...workspace,
    });
    const screen = render(Notice, { context: studioContext(h.studio) });
    return Object.assign(h, { screen });
}

it("warns when another session consumes the remaining project balance and clears on correction", async () => {
    const h = show();
    await tick();
    h.route = async () => response(200, { alert: project });
    expect(await h.tick()).toBe(30000);
    await expect
        .element(page.getByText(/training · \$0.34 left this month/))
        .toBeVisible();
    expect(h.calls.at(-1)?.path).toBe("/v1/workspace-budget/notice");
    h.route = async () =>
        response(200, {
            alert: { ...project, status: "exhausted", other_alerts: 1 },
        });
    await h.tick();
    await expect
        .element(page.getByText(/Monthly limit reached · 1 more alert/))
        .toBeVisible();
    h.studio.pageChanged("models");
    await tick();
    h.route = async () => response(200, { alert: null });
    await h.tick();
    await expect.element(review()).not.toBeInTheDocument();
    expect(h.calls.every((c) => !c.options.method)).toBe(true);
    expect(h.calls).toHaveLength(3);
});

it("shows update failures without claiming an old balance is current and recovers", async () => {
    const h = show({ budget_alert: project });
    await tick();
    h.route = async () => response(503, {});
    await h.tick();
    await expect
        .element(page.getByText(/Budget updates unavailable/))
        .toBeVisible();
    await expect
        .element(page.getByText(/left this month/))
        .not.toBeInTheDocument();
    h.route = async () => response(200, { alert: project });
    await h.tick();
    await expect.element(page.getByText(/left this month/)).toBeVisible();
    h.route = async () => response(403, {});
    await h.tick();
    await tick();
    expect(h.studio.workspace?.budget_alert).toBeUndefined();
    expect(h.studio.polls.has("budget.notice")).toBe(false);
});

it("aborts in-flight notices in hidden tabs and checks immediately when the tab returns", async () => {
    const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(false);
    const h = show();
    await tick();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    const reading = h.tick();
    await until(() => pending.requested);
    expect(h.readTimers()).toHaveLength(0);
    hidden.mockReturnValue(true);
    document.dispatchEvent(new Event("visibilitychange"));
    expect(h.calls[0].options.signal?.aborted).toBe(true);
    pending.resolve(response(200, { alert: project }));
    await reading;
    expect(h.studio.workspace?.budget_alert).toBeUndefined();
    expect(h.studio.polls.has("budget.notice")).toBe(false);
    hidden.mockReturnValue(false);
    document.dispatchEvent(new Event("visibilitychange"));
    h.route = async () => response(200, { alert: project });
    expect(await h.tick()).toBe(0);
    await expect.element(review()).toBeVisible();
    await (await h.screen).unmount();
    document.dispatchEvent(new Event("visibilitychange"));
    expect(h.readTimers()).toHaveLength(0);
});

it("ignores a late result on account change, role loss and the Budgets page", async () => {
    const h = show();
    await tick();
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    const reading = h.tick();
    await until(() => pending.requested);
    h.studio.workspaceId = "ws-abcdabcdabcdabcd";
    h.studio.epoch++;
    h.studio.workspace = {
        tenant: "other",
        workspace_role: "admin",
        errors: [],
    };
    await tick();
    pending.resolve(response(200, { alert: project }));
    await reading;
    expect(h.studio.workspace.budget_alert).toBeUndefined();
    h.route = async () => response(200, { alert: project });
    await h.tick();
    expect(h.calls.at(-1)?.path).toMatch(/^\/w\/ws-abcdabcdabcdabcd\/v1\//);
    await expect.element(review()).toBeVisible();
    h.studio.page = "budgets";
    await tick();
    expect(h.studio.polls.has("budget.notice")).toBe(false);
    await expect.element(review()).not.toBeInTheDocument();
    h.studio.page = "training";
    h.studio.workspace.workspace_role = "operator";
    await tick();
    expect(h.studio.polls.has("budget.notice")).toBe(false);
    h.studio.workspace.workspace_role = "viewer";
    await tick();
    expect(h.studio.polls.has("budget.notice")).toBe(false);
    await expect.element(review()).not.toBeInTheDocument();
});

it("wraps the longest allowed project name on a phone", async () => {
    await page.viewport(360, 850);
    show({
        budget_alert: { ...project, project: "p".repeat(63), other_alerts: 32 },
    });
    await expect.element(review()).toBeVisible();
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(360);
});

it("uses the full balance on Billing without racing it with a second read", async () => {
    const h = show({ budget_alert: project });
    h.studio.token = "";
    h.studio.session = companySession();
    h.studio.pageChanged("billing");
    await tick();
    expect(h.studio.polls.has("budget.notice")).toBe(false);
    await expect.element(review()).toBeVisible();
    h.studio.pageChanged("models");
    await tick();
    expect(h.studio.polls.has("budget.notice")).toBe(true);
});
