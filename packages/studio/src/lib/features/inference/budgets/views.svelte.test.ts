import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    type Harness,
} from "#lib/test/studio-harness.ts";
import { openInferenceBudget, openInferenceBudgets } from "../open.ts";
import type { InferenceBudget, InferenceEndpoint } from "../types.ts";
import BudgetCard from "./budget-card.svelte";
import ChargeDetails from "./charge-details.svelte";
import { budgetDetailViews } from "./detail-views.ts";
import { openReconcileCharge } from "./forms.ts";
import type { ChargeRecord } from "./types.ts";

afterEach(() => {
    resetShell();
    vi.unstubAllGlobals();
});

function budget(over: Partial<InferenceBudget> = {}): InferenceBudget {
    return {
        config: {
            name: "pilot",
            project: "lab",
            max_usd: "10.000000",
            reserve_per_request_usd: "0.100000",
            max_concurrency: 4,
            approval_ref: "TICKET-1",
        },
        enabled: true,
        held_usd: "0.200000",
        recorded_charges_usd: "1.500000",
        available_usd: "8.300000",
        over_limit_usd: "0.000000",
        requests: 3,
        unknown_estimates: 0,
        review_required: 0,
        pending: 1,
        can_dispatch: true,
        ...over,
    };
}

const endpoint = (
    over: Partial<InferenceEndpoint> = {},
): InferenceEndpoint => ({
    config: { name: "chat" },
    enabled: true,
    credential_configured: true,
    budget: null,
    ...over,
});

const charge = (over: Partial<ChargeRecord> = {}): ChargeRecord => ({
    id: "0123456789abcdef",
    endpoint: "chat",
    status: "completed",
    budget: {
        name: "pilot",
        held_usd: "0.1",
        recorded_charge_usd: null,
        estimated_usd: "0.003",
        revision: 2,
    },
    ...over,
});

type Routes = Record<string, (body: unknown) => Response | Promise<Response>>;

function harness(routes: Routes = {}) {
    const h = connectHarness(createHarness());
    h.route = async (path, options) => {
        const route = routes[`${options.method ?? "GET"} ${path}`];
        if (route)
            return route(
                options.body ? JSON.parse(String(options.body)) : null,
            );
        if (path === "/v1/inference/aliases")
            return h.response(200, {
                items: [],
                errors: [],
                next_cursor: null,
            });
        return h.normal(path);
    };
    return h;
}

function mountHosts(h: Harness) {
    const context = studioContext(h.studio);
    render(DetailHost, { props: { views: budgetDetailViews }, context });
    render(FormHost, { context });
}

const writes = (h: Harness) =>
    h.calls
        .filter((c) => c.options.method && c.options.method !== "GET")
        .map((c) => ({
            path: c.path,
            body: JSON.parse(String(c.options.body)),
        }));

const detail = () => page.getByRole("dialog");

it("the budget card shows amounts, status and the review link, or offers setup", async () => {
    const h = harness();
    const context = studioContext(h.studio);
    const empty = await render(BudgetCard, {
        props: { endpoint: undefined },
        context,
    });
    expect(empty.container.textContent?.trim()).toBe("");
    await empty.unmount();

    const none = await render(BudgetCard, {
        props: { endpoint: endpoint() },
        context,
    });
    await expect
        .element(page.getByText("Set a budget before your first request"))
        .toBeVisible();
    await page.getByRole("button", { name: "Set up budget" }).click();
    expect(h.studio.detail?.view).toBe("inference-budgets");
    await none.unmount();

    const card = await render(BudgetCard, {
        props: {
            endpoint: endpoint({
                budget: budget({
                    can_dispatch: false,
                    over_limit_usd: "0.250000",
                }),
            }),
        },
        context,
    });
    const region = page.getByRole("region", { name: "Inference budget" });
    await expect.element(region.getByText("lab · pilot")).toBeVisible();
    await expect.element(region.getByText("At limit")).toBeVisible();
    await expect.element(region.getByText("$8.30")).toBeVisible();
    await expect
        .element(region.getByText("of $10.00 lifetime allowance"))
        .toBeVisible();
    await expect.element(region.getByText("$0.20")).toBeVisible();
    await expect.element(region.getByText("$1.50")).toBeVisible();
    await expect
        .element(
            region.getByText(
                "$0.10 held per request · 1/4 in flight across endpoints",
            ),
        )
        .toBeVisible();
    await expect
        .element(region.getByText("$0.25 over allowance"))
        .toBeVisible();
    await region.getByRole("button", { name: "Review budget" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "inference-budget:pilot",
        params: { name: "pilot" },
    });
    await card.unmount();

    await render(BudgetCard, {
        props: {
            endpoint: endpoint({ budget: budget({ enabled: false }) }),
            review: false,
        },
        context,
    });
    await expect.element(page.getByText("Paused")).toBeVisible();
    expect(
        page.getByRole("button", { name: "Review budget" }).query(),
    ).toBeNull();
    expect(writes(h)).toEqual([]);
});

it("the budget list reviews each budget and attaches only to an endpoint without one", async () => {
    const h = harness({
        "GET /v1/inference/budgets": () =>
            h.response(200, [
                budget(),
                budget({
                    config: { ...budget().config, name: "spare" },
                    enabled: false,
                }),
            ]),
    });
    h.studio.endpoints = [endpoint()];
    mountHosts(h);
    openInferenceBudgets(h.studio);
    await expect
        .element(detail().getByText("lab · $8.30 available of $10.00").first())
        .toBeVisible();
    await expect.element(detail().getByText("Active")).toBeVisible();
    await expect.element(detail().getByText("Paused")).toBeVisible();
    await expect
        .element(detail().getByText(/This does not cap your AWS bill/))
        .toBeVisible();
    expect(
        detail()
            .getByRole("button", { name: /^Attach / })
            .elements(),
    ).toHaveLength(2);

    h.studio.endpoints = [endpoint({ budget: budget() })];
    await expect
        .poll(() =>
            detail()
                .getByRole("button", { name: /^Attach / })
                .elements(),
        )
        .toHaveLength(0);

    await detail().getByRole("button", { name: "Review spare" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "inference-budget:spare",
        params: { name: "spare" },
    });
    expect(writes(h)).toEqual([]);
});

it("an empty budget list says how to start", async () => {
    const h = harness();
    mountHosts(h);
    openInferenceBudgets(h.studio);
    await expect
        .element(
            detail().getByText(
                "No budgets yet. Create one, then attach it to an endpoint.",
            ),
        )
        .toBeVisible();
});

it("creating a budget sends the reviewed allowance once and opens its review", async () => {
    const created = budget({
        config: {
            ...budget().config,
            name: "team-a",
            approval_ref: "TICKET-9",
        },
    });
    const h = harness({
        "POST /v1/inference/budgets": () => h.response(201, created),
        "GET /v1/inference/budgets/team-a": () => h.response(200, created),
        "GET /v1/inference/budgets/team-a/holds?after=0": () =>
            h.response(200, { items: [], next_cursor: null }),
    });
    mountHosts(h);
    openInferenceBudgets(h.studio);
    await detail().getByRole("button", { name: "Create budget" }).click();
    const form = page.getByRole("dialog", {
        name: "Create an inference budget",
    });
    await expect
        .element(form.getByLabelText("Budget name"))
        .toHaveValue("pilot-inference");
    await expect
        .element(form.getByLabelText("Total allowance (USD)"))
        .toHaveValue("10.00");
    await expect
        .element(form.getByLabelText("Hold per request (USD)"))
        .toHaveValue("0.10");
    await expect
        .element(form.getByLabelText("Requests in flight"))
        .toHaveValue(4);
    await expect
        .element(form.getByText(/The allowance cannot be edited or reset/))
        .toBeVisible();
    await form.getByLabelText("Budget name").fill("team-a");
    await form.getByLabelText("Project").fill("lab");
    await form.getByRole("button", { name: "Create budget" }).click();
    expect(writes(h)).toEqual([]);
    await form.getByLabelText("Budget review reference").fill("TICKET-9");
    await form.getByRole("button", { name: "Create budget" }).click();

    await expect
        .element(page.getByRole("dialog", { name: "team-a" }))
        .toBeVisible();
    expect(writes(h)).toEqual([
        {
            path: "/v1/inference/budgets",
            body: {
                name: "team-a",
                project: "lab",
                max_usd: "10.00",
                reserve_per_request_usd: "0.10",
                max_concurrency: 4,
                approval_ref: "TICKET-9",
            },
        },
    ]);
    expect(h.calls.some((c) => c.path === "/v1/inference/endpoints")).toBe(
        true,
    );
});

it("the budget review pages held requests and opens each with the comparison", async () => {
    const holds = (ids: string[], next: number | null) => ({
        items: ids.map((id) => charge({ id, status: "pending" })),
        next_cursor: next,
    });
    const h = harness({
        "GET /v1/inference/budgets/pilot": () =>
            h.response(200, budget({ review_required: 2 })),
        "GET /v1/inference/budgets/pilot/events": () =>
            h.response(200, [{ seq: 1, action: "created", detail: {} }]),
        "GET /v1/inference/budgets/pilot/holds?after=0": () =>
            h.response(200, holds(["aaaaaaaaaaaa1"], 50)),
        "GET /v1/inference/budgets/pilot/holds?after=50": () =>
            h.response(200, holds(["bbbbbbbbbbbb2"], null)),
    });
    mountHosts(h);
    openInferenceBudget(h.studio, "pilot", "run-a");
    await expect
        .element(detail().getByText("Token estimates do not release funds."))
        .toBeVisible();
    await expect
        .element(
            detail().getByText(
                "2 request(s) exceeded their reserve. Reconcile their charges before resuming.",
            ),
        )
        .toBeVisible();
    await expect
        .element(detail().getByText("Approval and billing scope"))
        .toBeVisible();
    await detail().getByText("Approval and billing scope").click();
    await expect
        .element(detail().getByText(/Approval: TICKET-1\./))
        .toBeVisible();
    await expect
        .element(
            detail().getByRole("button", {
                name: "Audit trail · first 1 events",
            }),
        )
        .toBeVisible();
    const held = detail().getByRole("region", {
        name: "Requests with held funds",
    });
    await expect.element(held.getByText("aaaaaaaaaa")).toBeVisible();
    expect(held.getByRole("button", { name: "First page" }).query()).toBeNull();

    await held.getByRole("button", { name: "Next holds" }).click();
    await expect.element(held.getByText("bbbbbbbbbb")).toBeVisible();
    expect(held.getByRole("button", { name: "Next holds" }).query()).toBeNull();
    await held.getByRole("button", { name: "First page" }).click();
    await expect.element(held.getByText("aaaaaaaaaa")).toBeVisible();

    await held
        .getByRole("button", { name: "Open request aaaaaaaaaa · chat" })
        .click();
    expect(h.studio.detail).toMatchObject({
        key: "inference-request:aaaaaaaaaaaa1",
        params: { id: "aaaaaaaaaaaa1", runId: "run-a" },
    });
    expect(writes(h)).toEqual([]);
});

it("keeps long batches of holds readable and paginates without a second read", async () => {
    const endpoint = "managed-" + "f".repeat(32);
    const items = Array.from({ length: 12 }, (_, i) =>
        charge({
            id: "request-" + i,
            endpoint,
            started_at: "2026-12-15T12:10:01Z",
        }),
    );
    const h = harness({
        "GET /v1/inference/budgets/pilot": () => h.response(200, budget()),
        "GET /v1/inference/budgets/pilot/events": () => h.response(200, []),
        "GET /v1/inference/budgets/pilot/holds?after=0": () =>
            h.response(200, { items, next_cursor: 50 }),
    });
    mountHosts(h);
    openInferenceBudget(h.studio, "pilot");
    const list = detail().getByRole("region", {
        name: "Requests with held funds",
    });
    await expect.element(list.getByText("1–10 of 12 loaded")).toBeVisible();
    expect(
        list
            .getByRole("button", { name: /^Open request .* · Managed model/ })
            .elements(),
    ).toHaveLength(10);
    expect(list.element().textContent).not.toContain(endpoint);
    const calls = h.calls.length;
    await list.getByRole("button", { name: "Next", exact: true }).click();
    await expect.element(list.getByText("11–12 of 12 loaded")).toBeVisible();
    await expect
        .element(list.getByRole("button", { name: "Next holds" }))
        .toBeVisible();
    await list.getByRole("button", { name: "Previous" }).click();
    await expect.element(list.getByText("1–10 of 12 loaded")).toBeVisible();
    expect(h.calls).toHaveLength(calls);
});

function reviewRoutes(h: () => Harness, b: () => InferenceBudget): Routes {
    return {
        "GET /v1/inference/budgets/pilot": () => h().response(200, b()),
        "GET /v1/inference/budgets/pilot/holds?after=0": () =>
            h().response(200, { items: [], next_cursor: null }),
    };
}

it("shows a paused budget's exact session until the operator confirms cleanup", async () => {
    const id = "a".repeat(32);
    const session = {
        run_id: id,
        name: "pilot-model",
        model: "base",
        phase: "serving",
        stop_requested: false,
        serving_hold_usd: "1.000000",
        hourly_usd: "1.1267",
        rate_basis: "instance",
        expires_at: 1_900_000_000,
        idle_expires_at: 1_899_999_950,
        customer_compute: {
            owner: "customer",
            provider: "aws",
            reference_suffix: "1234",
            workspace: "home",
        },
    };
    let items = [session];
    const h: Harness = harness({
        ...reviewRoutes(
            () => h,
            () => budget({ enabled: false, can_dispatch: false }),
        ),
        "GET /v1/managed-runs/budget-sessions?budget=pilot": () =>
            h.response(200, { budget: "pilot", project: "lab", items }),
    });
    mountHosts(h);
    openInferenceBudget(h.studio, "pilot");
    const panel = detail().getByRole("region", { name: "Managed compute" });
    const refresh = panel.getByRole("button", { name: "Refresh sessions" });
    await expect.element(panel.getByText(/Charges can continue/)).toBeVisible();
    await expect
        .element(panel.getByText(/AWS SageMaker · Account ending in 1234/))
        .toBeVisible();
    await expect
        .element(panel.getByText(/\$1\.1267\/h before\s+credits/))
        .toBeVisible();
    await expect.element(panel.getByText(/Idle stop/)).toBeVisible();
    items = [{ ...session, stop_requested: true }];
    await refresh.click();
    await expect.element(panel.getByText(/Stopping/)).toBeVisible();
    await expect.element(panel.getByText(/Idle stop/)).not.toBeInTheDocument();
    items = [];
    await refresh.click();
    await expect
        .element(panel.getByText(/No active managed runs/))
        .toBeVisible();
    items = [session];
    await refresh.click();
    await panel.getByRole("button", { name: "View session" }).click();
    expect(h.studio.detail?.key).toBe("managed-run:" + id);
    expect(h.studio.detail?.params?.section).toBe("budget");
    expect(writes(h)).toEqual([]);
});

it("keeps budget controls available when a session check cannot verify the workspace", async () => {
    const h: Harness = harness({
        ...reviewRoutes(
            () => h,
            () => budget(),
        ),
        "GET /v1/managed-runs/budget-sessions?budget=pilot": () =>
            h.response(200, {
                budget: "pilot",
                project: "lab",
                items: [
                    {
                        run_id: "b".repeat(32),
                        name: "foreign",
                        customer_compute: {
                            provider: "aws",
                            owner: "customer",
                            reference_suffix: "4321",
                            workspace: "ws-" + "7".repeat(16),
                        },
                    },
                ],
            }),
    });
    mountHosts(h);
    openInferenceBudget(h.studio, "pilot");
    await expect
        .element(detail().getByText(/Couldn’t check sessions/))
        .toBeVisible();
    await expect
        .element(detail().getByRole("button", { name: "View session" }))
        .not.toBeInTheDocument();
    await expect
        .element(detail().getByRole("button", { name: "Pause budget" }))
        .toBeVisible();
    expect(writes(h)).toEqual([]);
});

it("locks the original allowance and only checks status when both the write reply and the first read are lost", async () => {
    let reads = 0;
    const h: Harness = harness({
        ...reviewRoutes(
            () => h,
            () => budget(),
        ),
        "POST /v1/inference/budgets": () => {
            throw new TypeError("connection closed");
        },
        "GET /v1/inference/budgets/pilot": () =>
            ++reads === 1 ? h.response(503, {}) : h.response(200, budget()),
    });
    mountHosts(h);
    openInferenceBudgets(h.studio);
    await detail().getByRole("button", { name: "Create budget" }).click();
    const form = page.getByRole("dialog", {
        name: "Create an inference budget",
    });
    await form.getByLabelText("Budget name").fill("pilot");
    await form.getByLabelText("Project").fill("lab");
    await form.getByLabelText("Budget review reference").fill("TICKET-1");
    await form.getByRole("button", { name: "Create budget" }).click();
    await expect
        .element(form.getByRole("alert"))
        .toHaveTextContent("Check status");
    await expect.element(form.getByLabelText("Budget name")).toBeDisabled();
    await expect
        .element(form.getByLabelText("Total allowance (USD)"))
        .toHaveValue("10.00");
    await form.getByRole("button", { name: "Check status" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "pilot" }))
        .toBeVisible();
    expect(writes(h)).toHaveLength(1);
    expect(h.studio.notice.message).toContain("Verified");
});
it.each([true, false])(
    "reads a lost state change once and reports the observed state, initially enabled %s",
    async (enabled) => {
        let current = enabled;
        const h: Harness = harness({
            ...reviewRoutes(
                () => h,
                () => budget({ enabled: current }),
            ),
            "POST /v1/inference/budgets/pilot/state": () => {
                current = !current;
                throw new TypeError("disconnected");
            },
        });
        mountHosts(h);
        openInferenceBudget(h.studio, "pilot", "run-1");
        const action = enabled ? "Pause budget" : "Resume budget";
        await detail().getByRole("button", { name: action }).click();
        const form = page.getByRole("dialog", { name: action });
        await form.getByLabelText("Review reference or reason").fill("Review");
        await form.getByRole("button", { name: action }).click();
        await expect
            .element(
                detail().getByRole("button", {
                    name: enabled ? "Resume budget" : "Pause budget",
                }),
            )
            .toBeVisible();
        expect(h.studio.detail?.params).toEqual({
            name: "pilot",
            runId: "run-1",
        });
        expect(h.studio.notice.error).toBe(false);
        expect(h.studio.notice.message).toContain(
            enabled ? "paused" : "active",
        );
        expect(writes(h)).toHaveLength(1);
    },
);
it("keeps all create, attach and state actions out of viewer reviews", async () => {
    const h: Harness = harness({
        ...reviewRoutes(
            () => h,
            () => budget(),
        ),
        "GET /v1/inference/budgets": () => h.response(200, [budget()]),
    });
    h.studio.workspace!.workspace_role = "viewer";
    h.studio.endpoints = [endpoint()];
    mountHosts(h);
    openInferenceBudgets(h.studio);
    await expect
        .element(detail().getByRole("button", { name: "Review pilot" }))
        .toBeVisible();
    await expect
        .element(
            detail().getByRole("button", { name: /Create budget|Attach / }),
        )
        .not.toBeInTheDocument();
    await detail().getByRole("button", { name: "Review pilot" }).click();
    await expect.element(detail().getByText(/Token estimates/)).toBeVisible();
    await expect
        .element(
            detail().getByRole("button", {
                name: /Pause budget|Resume budget|Attach /,
            }),
        )
        .not.toBeInTheDocument();
    expect(writes(h)).toEqual([]);
});

it.each(["pilot", "separate"])(
    "checks the endpoint itself after losing an attachment reply, observed budget %s",
    async (bound) => {
        let reads = 0;
        const h: Harness = harness({
            ...reviewRoutes(
                () => h,
                () => budget(),
            ),
            "POST /v1/inference/endpoints/chat/budget": () => {
                throw new TypeError("lost");
            },
            "GET /v1/inference/endpoints/chat": () => {
                reads++;
                return h.response(
                    200,
                    endpoint({
                        config: { name: reads === 1 ? "other" : "chat" },
                        budget: budget({
                            config: { ...budget().config, name: bound },
                        }),
                    }),
                );
            },
        });
        h.studio.endpoints = [endpoint()];
        mountHosts(h);
        openInferenceBudget(h.studio, "pilot");
        await detail().getByRole("button", { name: "Attach to chat" }).click();
        const form = page.getByRole("dialog", { name: "Attach budget" });
        await form.getByRole("checkbox").click();
        await form.getByRole("button", { name: "Attach budget" }).click();
        await expect
            .element(form.getByRole("alert"))
            .toHaveTextContent("Check status");
        await form.getByRole("button", { name: "Check status" }).click();
        await expect
            .poll(() => h.studio.notice.message)
            .toContain(
                bound === "pilot"
                    ? "Verified the endpoint"
                    : "different allowance",
            );
        expect(h.studio.notice.error).toBe(bound !== "pilot");
        expect(reads).toBe(2);
        expect(writes(h)).toHaveLength(1);
    },
);

it("warns if the server still shows the opposite state after losing a pause response", async () => {
    const h: Harness = harness({
        ...reviewRoutes(
            () => h,
            () => budget(),
        ),
        "POST /v1/inference/budgets/pilot/state": () => h.response(504, {}),
    });
    mountHosts(h);
    openInferenceBudget(h.studio, "pilot");
    await detail().getByRole("button", { name: "Pause budget" }).click();
    const form = page.getByRole("dialog", { name: "Pause budget" });
    await form.getByLabelText("Review reference or reason").fill("Review");
    await form.getByRole("button", { name: "Pause budget" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toContain("currently active");
    expect(h.studio.notice.error).toBe(true);
    expect(writes(h)).toHaveLength(1);
});
it("attaching a budget needs the confirmation and sends the binding once", async () => {
    const h: Harness = harness({
        ...reviewRoutes(
            () => h,
            () => budget(),
        ),
        "POST /v1/inference/endpoints/chat/budget": () =>
            h.response(200, endpoint({ budget: budget() })),
    });
    h.studio.endpoints = [endpoint()];
    mountHosts(h);
    openInferenceBudget(h.studio, "pilot");
    await detail().getByRole("button", { name: "Attach to chat" }).click();
    const form = page.getByRole("dialog", { name: "Attach budget" });
    await expect
        .element(
            form.getByText(
                "Attach chat to pilot. $8.30 available, $0.10 held per request. This cannot be changed later. Previous requests are not included.",
            ),
        )
        .toBeVisible();
    await form.getByRole("button", { name: "Attach budget" }).click();
    expect(writes(h)).toEqual([]);
    await form.getByRole("checkbox").click();
    await form.getByRole("button", { name: "Attach budget" }).click();
    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Budget attached. No request has been sent.");
    expect(writes(h)).toEqual([
        {
            path: "/v1/inference/endpoints/chat/budget",
            body: { budget: "pilot" },
        },
    ]);
});

it("pausing and resuming need a reason and reopen the budget with the comparison", async () => {
    let enabled = true;
    const h: Harness = harness({
        ...reviewRoutes(
            () => h,
            () => budget({ enabled }),
        ),
        "POST /v1/inference/budgets/pilot/state": (body) => {
            enabled = (body as { enabled: boolean }).enabled;
            return h.response(200, budget({ enabled }));
        },
    });
    mountHosts(h);
    openInferenceBudget(h.studio, "pilot", "run-a");
    await detail().getByRole("button", { name: "Pause budget" }).click();
    const pause = page.getByRole("dialog", { name: "Pause budget" });
    await expect
        .element(pause.getByText(/Reserved requests may still finish/))
        .toBeVisible();
    await pause.getByRole("button", { name: "Pause budget" }).click();
    expect(writes(h)).toEqual([]);
    await pause.getByLabelText("Review reference or reason").fill("INC-4");
    await pause.getByRole("button", { name: "Pause budget" }).click();
    await expect
        .element(detail().getByRole("button", { name: "Resume budget" }))
        .toBeVisible();
    expect(h.studio.detail?.params).toEqual({ name: "pilot", runId: "run-a" });
    await expect
        .element(detail().getByRole("button", { name: "Back to comparison" }))
        .toBeVisible();

    await detail().getByRole("button", { name: "Resume budget" }).click();
    const resume = page.getByRole("dialog", { name: "Resume budget" });
    await resume
        .getByLabelText("Review reference or reason")
        .fill("INC-4 closed");
    await resume.getByRole("button", { name: "Resume budget" }).click();
    await expect
        .element(detail().getByRole("button", { name: "Pause budget" }))
        .toBeVisible();
    expect(writes(h)).toEqual([
        {
            path: "/v1/inference/budgets/pilot/state",
            body: { reason: "INC-4", enabled: false },
        },
        {
            path: "/v1/inference/budgets/pilot/state",
            body: { reason: "INC-4 closed", enabled: true },
        },
    ]);
});

it("charge details show the hold, the outcome review and the next step", async () => {
    const h = harness();
    const context = studioContext(h.studio);
    const pending = await render(ChargeDetails, {
        props: { record: charge({ status: "pending" }), runId: "run-a" },
        context,
    });
    await expect
        .element(page.getByText(/Pending requests cannot be reconciled/))
        .toBeVisible();
    expect(
        page.getByRole("button", { name: "Reconcile charge" }).query(),
    ).toBeNull();
    await page
        .getByRole("button", { name: "Review unresolved request" })
        .click();
    expect(h.studio.detail).toMatchObject({
        key: "inference-charge-recovery:0123456789abcdef",
        params: { id: "0123456789abcdef", runId: "run-a" },
    });
    await pending.unmount();

    const legacy = await render(ChargeDetails, {
        props: { record: charge({ budget: null }) },
        context,
    });
    await expect
        .element(page.getByText("This request predates budget accounting."))
        .toBeVisible();
    expect(page.getByRole("button").query()).toBeNull();
    await legacy.unmount();

    await render(ChargeDetails, {
        props: {
            record: charge({
                status: "unknown",
                budget: { ...charge().budget!, recorded_charge_usd: "0.02" },
                unknown_review: {
                    actor: "operator@example.com",
                    at: "2026-12-10T01:00:00Z",
                    evidence_ref: "INC-7",
                },
            }),
        },
        context,
    });
    const review = page.getByRole("region", { name: "Outcome review" });
    await expect
        .element(review.getByText("operator@example.com"))
        .toBeVisible();
    await expect.element(review.getByText("INC-7")).toBeVisible();
    const funds = page.getByRole("region", { name: "Charge review" });
    await expect.element(funds.getByText("$0.10")).toBeVisible();
    await expect.element(funds.getByText("$0.02")).toBeVisible();
    await expect.element(funds.getByText("$0.003")).toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Correct recorded charge" }))
        .toBeVisible();
    await expect
        .element(page.getByText(/Estimates alone do not establish a charge/))
        .toBeVisible();
    expect(writes(h)).toEqual([]);
});

it("reconciling never copies the token estimate and sends the revision it read", async () => {
    let record = charge();
    const h: Harness = harness({
        "GET /v1/inference/requests/0123456789abcdef": () =>
            h.response(200, record),
        "POST /v1/inference/requests/0123456789abcdef/charge": () =>
            h.response(409, {
                detail: "This charge changed. Review the request again.",
            }),
    });
    mountHosts(h);

    record = charge({ status: "pending" });
    await expect(openReconcileCharge(h.studio, record.id)).rejects.toThrow(
        "This request cannot be reconciled yet.",
    );
    record = charge({ budget: null });
    await expect(openReconcileCharge(h.studio, record.id)).rejects.toThrow(
        "This request cannot be reconciled yet.",
    );
    expect(h.studio.form).toBeNull();

    record = charge();
    await openReconcileCharge(h.studio, record.id);
    const form = page.getByRole("dialog", { name: "Reconcile request charge" });
    await expect
        .element(form.getByLabelText("Confirmed charge (USD)"))
        .toHaveValue("");
    await expect
        .element(form.getByText(/Do not copy a token estimate/))
        .toBeVisible();
    await form.getByLabelText("Confirmed charge (USD)").fill("0.003");
    await form
        .getByLabelText("Reconciliation evidence reference")
        .fill("Billing line 12");
    await form.getByRole("checkbox").click();
    await form.getByRole("button", { name: "Record charge" }).click();
    await expect
        .element(
            form.getByText("This charge changed. Review the request again."),
        )
        .toBeVisible();
    expect(writes(h)).toEqual([
        {
            path: "/v1/inference/requests/0123456789abcdef/charge",
            body: {
                charge_usd: "0.003",
                evidence_ref: "Billing line 12",
                expected_revision: 2,
            },
        },
    ]);
    expect(h.studio.detail).toBeNull();

    await form.getByRole("button", { name: "Cancel" }).click();
    record = charge({
        budget: {
            ...charge().budget!,
            recorded_charge_usd: "0.004",
            revision: 3,
        },
    });
    await openReconcileCharge(h.studio, record.id);
    await expect
        .element(
            page
                .getByRole("dialog", { name: "Reconcile request charge" })
                .getByLabelText("Confirmed charge (USD)"),
        )
        .toHaveValue("0.004");
});
