import { expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    until,
    response,
} from "#lib/test/studio-harness.ts";
import { sagemakerCatalog, writesOf } from "./testing/fixtures.ts";
import { refreshBudgetCatalog } from "./managed.ts";
import CustomerBudget from "./customer-budget.svelte";

const digest = "a".repeat(64);
const form = {} as HTMLFormElement;
const amounts = {
    max_usd: "2.00",
    reserve_per_request_usd: "0.10",
    max_concurrency: 1,
    approval_ref: "test-only",
};
const config = { name: "orders-budget", project: "orders" };
const catalog = (
    status:
        | "missing"
        | "ready"
        | "paused"
        | "wrong_project"
        | "unavailable" = "missing",
) =>
    sagemakerCatalog({
        project: config.project,
        compute: { profile_sha256: digest },
        customer_compute: {
            owner: "customer",
            provider: "aws",
            workspace: "home",
            reference_suffix: "9876",
        },
        customer_budget: { name: config.name, status },
        inference_allowance:
            status === "ready"
                ? { enabled: true, remaining_requests: 20 }
                : null,
    });

async function setup(
    role: "operator" | "viewer" = "operator",
    showReady = false,
) {
    const h = connectHarness(createHarness(), { workspace_role: role });
    h.studio.managed.catalog = catalog();
    const view = await render(CustomerBudget, {
        props: { showReady },
        context: studioContext(h.studio),
    });
    return { h, view };
}

it("loads a direct company budget link without requesting run history, and retries failed reads", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "operator" });
    h.studio.accountOnly = true;
    let fail = true;
    h.route = async () =>
        fail ? response(503, {}) : response(200, catalog("ready"));
    const view = await render(CustomerBudget, {
        props: { showReady: true, refreshKey: 0 },
        context: studioContext(h.studio),
    });
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent("inference budget");
    await expect.element(view.getByRole("button")).not.toBeInTheDocument();
    fail = false;
    await view.rerender({ showReady: true, refreshKey: 1 });
    await expect.element(view.getByText(/20 requests left/)).toBeVisible();
    expect(h.calls.map((c) => c.path)).toEqual([
        "/v1/managed-runs/catalog",
        "/v1/managed-runs/catalog",
    ]);
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps a newer budget decision when a previous read finishes last", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "operator" });
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    const read = refreshBudgetCatalog(h.studio);
    await until(() => pending.requested);
    h.studio.managed.catalog = catalog("paused");
    pending.resolve(response(200, catalog("ready")));
    await read;
    expect(h.studio.managed.catalog?.customer_budget?.status).toBe("paused");
});

it("discards a catalog that arrives after the workspace changes", async () => {
    const h = connectHarness(createHarness(), { workspace_role: "operator" });
    const pending = deferred<Response>();
    h.route = () => pending.wait();
    const read = refreshBudgetCatalog(h.studio);
    await until(() => pending.requested);
    h.studio.epoch++;
    h.studio.workspaceId = "ws-aaaaaaaaaaaaaaaa";
    pending.resolve(response(200, catalog()));
    await read;
    expect(h.studio.managed.catalog).toBeNull();
});

it("creates only the budget named by the current account and reloads the allowance", async () => {
    const { h, view } = await setup();
    h.route = async (path) => {
        if (path === "/v1/managed-runs/inference-budget")
            return response(201, {
                config: { ...amounts, ...config },
                enabled: true,
            });
        if (path === "/v1/managed-runs/catalog")
            return response(200, catalog("ready"));
        if (path === "/v1/managed-runs") return response(200, { items: [] });
        throw new Error("Unexpected request");
    };
    await view.getByText("Set up budget").click();
    expect(writesOf(h.calls)).toHaveLength(0);
    const request = h.studio.form!;
    expect(request.description).toContain("9876");
    expect(request.description).toContain("orders-budget");
    expect(request.fields.map((f) => f.name)).toEqual([
        "max_usd",
        "reserve_per_request_usd",
        "max_concurrency",
        "approval_ref",
    ]);
    expect(
        request.fields.slice(0, 2).every((f) => f.value === "" && f.required),
    ).toBe(true);
    await request.onSubmit(
        { ...amounts, name: "other", project: "other" },
        form,
    );
    const calls = writesOf(h.calls);
    expect(calls).toHaveLength(1);
    const { path, options } = calls[0];
    expect(path).toBe("/v1/managed-runs/inference-budget");
    expect(options.headers["X-Faraday-Profile-SHA256"]).toBe(digest);
    expect(JSON.parse(String(options.body))).toEqual({ ...amounts, ...config });
    expect(h.studio.managed.catalog?.customer_budget?.status).toBe("ready");
    await expect
        .element(view.getByText("Set up budget"))
        .not.toBeInTheDocument();
});

it.each([
    "profile",
    "viewer",
    "different workspace",
    "permission",
    "created",
] as const)(
    "cancels stale budget setup after a change to %s",
    async (change) => {
        const { h, view } = await setup();
        await view.getByText("Set up budget").click();
        const request = h.studio.form!;
        if (change === "profile")
            h.studio.managed.catalog!.compute!.profile_sha256 = "b".repeat(64);
        if (change === "viewer") h.studio.workspace!.workspace_role = "viewer";
        if (change === "different workspace")
            h.studio.managed.catalog!.customer_compute!.workspace =
                "ws-aaaaaaaaaaaaaaaa";
        if (change === "permission") h.studio.epoch++;
        if (change === "created") h.studio.managed.catalog = catalog("ready");
        await expect(request.onSubmit(amounts, form)).rejects.toThrow(
            /connection changed/,
        );
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

const checkBudget = "/v1/inference/budgets/orders-budget";
const reviewed = {
    enabled: true,
    config: {
        ...config,
        ...amounts,
        max_usd: "2.000000",
        reserve_per_request_usd: "0.100000",
    },
};
it.each(["lost", "truncated", "timeout", "service error"] as const)(
    "confirms the exact profile allowance after a %s response and never reposts",
    async (failure) => {
        const { h, view } = await setup();
        h.route = async (path) => {
            if (path === checkBudget) return response(200, reviewed);
            if (path === "/v1/managed-runs/catalog")
                return response(200, catalog("ready"));
            if (failure === "lost") throw new TypeError("disconnected");
            if (failure === "truncated")
                return new Response("{", { status: 201 });
            return response(failure === "timeout" ? 408 : 503, {});
        };
        await view.getByText("Set up budget").click();
        await h.studio.form!.onSubmit(amounts, form);
        expect(h.calls.map((c) => c.path)).toEqual([
            "/v1/managed-runs/inference-budget",
            checkBudget,
            "/v1/managed-runs/catalog",
        ]);
        expect(writesOf(h.calls)).toHaveLength(1);
        expect(h.studio.notice).toMatchObject({
            error: false,
            message: "Verified the saved inference budget.",
        });
        expect(h.studio.managed.catalog?.customer_budget?.status).toBe("ready");
    },
);
it.each([
    { max_usd: "2.000001" },
    { reserve_per_request_usd: "0.099999" },
    { max_concurrency: 2 },
    { approval_ref: "different" },
    { project: "elsewhere" },
])("sends a conflicting receipt to review for %j", async (difference) => {
    const { h, view } = await setup();
    h.route = async (path) => {
        if (path === "/v1/managed-runs/catalog")
            return response(
                200,
                catalog("project" in difference ? "wrong_project" : "ready"),
            );
        if (path === checkBudget)
            return response(200, {
                ...reviewed,
                config: { ...reviewed.config, ...difference },
            });
        throw new TypeError("lost");
    };
    await view.getByText("Set up budget").click();
    await h.studio.form!.onSubmit(amounts, form);
    expect(h.studio.notice.error).toBe(true);
    expect(h.studio.notice.message).toContain("different settings");
    expect(h.studio.detail?.key).toBe(
        "project" in difference ? undefined : "inference-budget:orders-budget",
    );
    expect(writesOf(h.calls)).toHaveLength(1);
});
it.each([403, 409, 422, 503])(
    "keeps a definite %i rejection actionable without reading another budget",
    async (status) => {
        const { h, view } = await setup();
        h.route = async () =>
            new Response(JSON.stringify({ detail: "Rejected before write" }), {
                status,
                headers:
                    status === 503
                        ? { "X-Faraday-Request-Accepted": "false" }
                        : {},
            });
        await view.getByText("Set up budget").click();
        await expect(h.studio.form!.onSubmit(amounts, form)).rejects.toThrow(
            "Rejected before write",
        );
        expect(h.calls).toHaveLength(1);
        expect(h.studio.managed.catalog?.customer_budget?.status).toBe(
            "missing",
        );
    },
);
it("never confirms an uncertain write against a replacement profile", async () => {
    const { h, view } = await setup();
    const reply = deferred<Response>();
    h.route = async (path) => {
        if (path === checkBudget) return reply.wait();
        throw new TypeError("lost");
    };
    await view.getByText("Set up budget").click();
    const submit = h.studio.form!.onSubmit(amounts, form);
    await until(() => reply.requested);
    h.studio.managed.catalog!.compute!.profile_sha256 = "b".repeat(64);
    reply.resolve(response(200, reviewed));
    await expect(submit).rejects.toThrow("connection changed");
    expect(h.studio.managed.catalog?.customer_budget?.status).toBe("missing");
    expect(h.calls).toHaveLength(2);
});

it("keeps a saved budget in check-only mode when the catalog fails to refresh", async () => {
    const { h, view } = await setup();
    let reads = 0;
    h.route = async (path) => {
        if (path === "/v1/managed-runs/inference-budget")
            return response(201, reviewed);
        if (path === checkBudget) return response(200, reviewed);
        if (path === "/v1/managed-runs/catalog")
            return ++reads === 1
                ? response(503, {})
                : response(200, catalog("ready"));
        throw new Error("unexpected route");
    };
    await view.getByText("Set up budget").click();
    const request = h.studio.form!;
    await expect(request.onSubmit(amounts, form)).rejects.toThrow(
        "Check status",
    );
    expect(h.studio.managed.catalog?.customer_budget?.status).toBe("missing");
    await request.onSubmit({}, form);
    expect(h.studio.managed.catalog?.customer_budget?.status).toBe("ready");
    expect(writesOf(h.calls)).toHaveLength(1);
    expect(h.calls.map((c) => c.path)).toEqual([
        "/v1/managed-runs/inference-budget",
        "/v1/managed-runs/catalog",
        checkBudget,
        "/v1/managed-runs/catalog",
    ]);
});

it("does not retry an uncertain create after a read returns 404 or a different name", async () => {
    const { h, view } = await setup();
    let reads = 0;
    h.route = async (path) => {
        if (path === checkBudget)
            return ++reads === 1
                ? response(404, {})
                : response(200, {
                      ...reviewed,
                      config: { ...reviewed.config, name: "unrelated" },
                  });
        throw new TypeError("lost");
    };
    await view.getByText("Set up budget").click();
    const request = h.studio.form!;
    await expect(request.onSubmit(amounts, form)).rejects.toThrow("No record");
    await expect(request.onSubmit({}, form)).rejects.toThrow("Check status");
    h.studio.workspace!.workspace_role = "viewer";
    await expect(request.onSubmit({}, form)).rejects.toThrow(
        "connection changed",
    );
    expect(writesOf(h.calls)).toHaveLength(1);
    expect(reads).toBe(2);
});

it("keeps active runs reachable without creating or replacing a budget that needs review", async () => {
    const { h, view } = await setup("operator", true);
    h.studio.managed.catalog = catalog("unavailable");
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent("Active GPUs may still incur charges");
    await expect
        .element(view.getByRole("link", { name: "Review runs" }))
        .toBeVisible();
    await expect.element(view.getByRole("button")).not.toBeInTheDocument();
    h.studio.managed.catalog = sagemakerCatalog({
        inference_budget_unavailable: true,
        inference_allowance: null,
    });
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent("Request budget needs review");
    await expect.element(view.getByRole("button")).not.toBeInTheDocument();
    h.studio.managed.catalog = catalog("ready");
    await expect.element(view.getByText(/20 requests left/)).toBeVisible();
    await expect.element(view.getByRole("alert")).not.toBeInTheDocument();
    expect(h.calls).toHaveLength(0);
});

it("keeps the viewer read-only and never redirects a budget from another project", async () => {
    const { h, view } = await setup("viewer");
    await expect
        .element(view.getByText(/Ask an operator to create/))
        .toBeVisible();
    await expect.element(view.getByRole("button")).not.toBeInTheDocument();
    h.studio.managed.catalog = catalog("paused");
    await expect
        .element(view.getByText("Inference budget paused"))
        .toBeVisible();
    await expect.element(view.getByRole("button")).not.toBeInTheDocument();
    h.studio.workspace!.workspace_role = "operator";
    h.studio.managed.catalog = catalog("wrong_project");
    await expect.element(view.getByText(/another project/)).toBeVisible();
    await expect.element(view.getByRole("button")).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("reviews existing budgets without automatically resuming or replacing them", async () => {
    const { h, view } = await setup("operator", true);
    h.studio.managed.catalog = catalog("ready");
    await expect.element(view.getByText(/20 requests left/)).toBeVisible();
    h.studio.managed.catalog!.inference_allowance!.remaining_requests = 0;
    await expect
        .element(view.getByText(/No serving requests left/))
        .toBeVisible();
    h.studio.managed.catalog = catalog("paused");
    await view.getByText("Review budget").click();
    expect(h.studio.detail?.key).toBe("inference-budget:orders-budget");
    expect(writesOf(h.calls)).toHaveLength(0);
});
