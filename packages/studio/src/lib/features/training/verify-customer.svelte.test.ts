import { it, expect } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
    until,
    response,
} from "#lib/test/studio-harness.ts";
import { savedIssue, savedUploads } from "../data/saved-uploads.ts";
import {
    sagemakerCatalog,
    savedExamples,
    writesOf,
} from "./testing/fixtures.ts";
import CustomerCompute from "./customer-compute.svelte";
import { displayAccount, type CloudName } from "./customer-compute.ts";

const pin = "a".repeat(64);
const url = "/v1/managed-runs/verify-connection";

async function panel(
    provider: CloudName = "aws",
    viewer = false,
    setupOnly = false,
) {
    const h = connectHarness(createHarness(), {
        workspace_role: viewer ? "viewer" : "operator",
    });
    const owner = {
        owner: "customer",
        provider,
        workspace: "home",
        reference_suffix: "1234",
    } as const;
    h.studio.managed.catalog = sagemakerCatalog({
        execution: provider === "aws" ? "aws-sagemaker" : "kubernetes",
        project: "orders",
        compute: { profile_sha256: pin },
        customer_compute: owner,
        ...(setupOnly ? { available: false, customer_setup_only: true } : {}),
    });
    const receipt = {
        profile_sha256: pin,
        status: "verified",
        project: "orders",
        customer_compute: owner,
        checked_at: "2026-12-21T16:11:00+00:00",
        checks:
            provider === "aws"
                ? [
                      "workload_identity",
                      "bucket_owner",
                      "bucket_region",
                      "public_access_block",
                      "encryption",
                  ]
                : provider === "kubernetes"
                  ? ["tenant_namespace", "shared_volume"]
                  : ["tenant_namespace", "shared_volume", "gpu_pool_accounts"],
    };
    const view = await render(CustomerCompute, {
        context: studioContext(h.studio),
    });
    if (!setupOnly) await view.getByText(displayAccount(owner)).click();
    const button = view.getByRole("button", { name: "Verify connection" });
    return { h, view, receipt, button };
}

it.each(["aws", "gcp", "azure", "kubernetes"] as const)(
    "checks the current %s destination on demand without submitting a job",
    async (provider) => {
        const { h, view, receipt, button } = await panel(provider);
        h.route = async () => response(200, receipt);
        expect(writesOf(h.calls)).toHaveLength(0);
        await button.click();
        await expect
            .element(
                view.getByText(
                    /GPU availability and credits remain unconfirmed/,
                ),
            )
            .toBeVisible();
        const calls = writesOf(h.calls);
        expect(calls).toHaveLength(1);
        expect(calls[0].path).toBe(url);
        expect(calls[0].options.body).toBeUndefined();
        expect(
            new Headers(calls[0].options.headers).get(
                "X-Faraday-Profile-SHA256",
            ),
        ).toBe(pin);
        h.studio.managed.catalog!.compute!.profile_sha256 = "b".repeat(64);
        await expect
            .element(view.getByText(/GPU availability and credits/))
            .not.toBeInTheDocument();
    },
);

it("discards an earlier success when a later check fails and keeps provider details private", async () => {
    const { h, view, receipt, button } = await panel();
    h.route = async () => response(200, receipt);
    await button.click();
    await expect.element(view.getByText(/encryption verified/)).toBeVisible();
    h.route = async () => response(409, { detail: "private-operator-message" });
    await button.click();
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/Connection unverified/);
    await expect
        .element(view.getByText(/private-operator-message|encryption verified/))
        .not.toBeInTheDocument();
});

it("ignores a late result for a different account", async () => {
    const { h, view, receipt, button } = await panel();
    const reply = deferred<Response>();
    h.route = async () => reply.wait();
    await button.click();
    await until(() => reply.requested);
    h.studio.managed.catalog!.customer_compute!.reference_suffix = "4321";
    await expect.element(view.getByText(/ending in 4321/)).toBeVisible();
    reply.resolve(response(200, receipt));
    await expect.element(button).toBeEnabled();
    await expect
        .element(view.getByText(/encryption verified/))
        .not.toBeInTheDocument();
});

it("rejects a mismatched receipt or incomplete checks", async () => {
    const { h, view, receipt, button } = await panel();
    for (const mismatch of [
        { project: "another" },
        { profile_sha256: "b".repeat(64) },
        {
            customer_compute: {
                ...receipt.customer_compute,
                workspace: "ws-" + "1".repeat(16),
            },
        },
        { checks: [] },
        { checked_at: "invalid" },
        { customer_setup_only: true },
    ]) {
        h.route = async () => response(200, { ...receipt, ...mismatch });
        await button.click();
        await expect
            .element(view.getByText(/Connection unverified/))
            .toBeVisible();
    }
});

it.each(["aws", "gcp", "azure", "kubernetes"] as const)(
    "checks %s before activation and clears the result after enabling compute",
    async (provider) => {
        const { h, view, receipt, button } = await panel(provider, false, true);
        await expect.element(view.getByText("Setup only")).toBeVisible();
        await expect
            .element(view.getByText(/Training and serving are off/))
            .toBeVisible();
        await expect
            .element(view.getByText(/This connection is unavailable/))
            .not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
        h.route = async () => response(200, receipt);
        await button.click();
        await expect
            .element(view.getByText(/Connection unverified/))
            .toBeVisible();
        h.route = async () =>
            response(200, { ...receipt, customer_setup_only: true });
        await button.click();
        await expect
            .element(view.getByText(/Next step for your operator/))
            .toBeVisible();
        await expect
            .element(view.getByText("FARADAY_APPLY_ENABLED=true"))
            .toBeVisible();
        const catalog = h.studio.managed.catalog!;
        delete catalog.customer_setup_only;
        catalog.available = true;
        await expect.element(view.getByText("Configured")).toBeVisible();
        await expect
            .element(view.getByText(/Next step for your operator/))
            .not.toBeInTheDocument();
        await expect
            .element(view.getByText(/GPU availability and credits/))
            .not.toBeInTheDocument();
        expect(writesOf(h.calls).map((c) => c.path)).toEqual([url, url]);
    },
);

it("hides setup checks for viewers and unavailable controllers", async () => {
    const { h, button, view } = await panel("aws", true, true);
    await expect
        .element(view.getByText(/Training and serving are off/))
        .toBeVisible();
    await expect.element(button).not.toBeInTheDocument();
    h.studio.workspace!.workspace_role = "operator";
    delete h.studio.managed.catalog!.customer_setup_only;
    await expect
        .element(view.getByText("Unavailable", { exact: true }))
        .toBeVisible();
    await expect.element(button).not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("keeps live provider reads unavailable to a viewer", async () => {
    const { h, button } = await panel("aws", true);
    await expect.element(button).not.toBeInTheDocument();
    expect(h.calls).toHaveLength(0);
});

it("checks the chosen model and clears the previous result when selection changes", async () => {
    const { h, view, receipt, button } = await panel();
    h.studio.managed.catalog!.models = [
        { name: "base", kind: "causal-lm", methods: ["sft"] },
        { name: "rating", kind: "reward-model", methods: ["reward"] },
    ];
    const select = view.getByRole("combobox", { name: "Model to check" });
    h.route = async () =>
        response(200, {
            ...receipt,
            model_files: { model: "base", status: "present" },
        });
    await expect.element(select).toHaveValue("base");
    await button.click();
    await expect.element(view.getByText(/Model files found/)).toBeVisible();
    expect(JSON.parse(String(writesOf(h.calls)[0].options.body))).toEqual({
        model: "base",
    });
    await select.selectOptions("rating");
    await expect
        .element(view.getByText(/Model files found/))
        .not.toBeInTheDocument();
    h.route = async () =>
        response(200, {
            ...receipt,
            status: "model_unavailable",
            model_files: { model: "rating", status: "unavailable" },
        });
    await button.click();
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/missing or incomplete/);
    await view.getByText("Install on the operator").click();
    await expect
        .element(
            view.getByText(
                `faraday managed install-model ./customer.json --workspace home --profile-sha256 ${pin} --model rating --source ./model`,
            ),
        )
        .toBeVisible();
    expect(JSON.parse(String(writesOf(h.calls)[1].options.body))).toEqual({
        model: "rating",
    });
    await expect
        .element(view.getByText(/encryption verified/))
        .not.toBeInTheDocument();
    h.route = async () =>
        response(200, {
            ...receipt,
            model_files: { model: "rating", status: "present" },
        });
    await button.click();
    await expect.element(view.getByText(/Model files found/)).toBeVisible();
    await expect.element(view.getByRole("alert")).not.toBeInTheDocument();
});

it("does not treat an older operator or a mismatched model as ready", async () => {
    const { h, view, receipt, button } = await panel();
    h.studio.managed.catalog!.models = [
        { name: "order", kind: "causal-lm", methods: ["sft"] },
    ];
    await expect
        .element(view.getByText("order", { exact: true }))
        .toBeVisible();
    h.route = async () => response(200, receipt);
    await button.click();
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/Model check unavailable/);
    h.route = async () =>
        response(200, {
            ...receipt,
            model_files: { model: "another", status: "present" },
        });
    await button.click();
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/Connection unverified/);
    h.route = async () =>
        response(200, {
            ...receipt,
            status: "model_unavailable",
            model_files: { model: "order", status: "oversized" },
        });
    await button.click();
    await expect.element(view.getByRole("alert")).toHaveTextContent(/5 GiB/);
    await expect
        .element(view.getByText(/Model files found/))
        .not.toBeInTheDocument();
});

it.each(["gcp", "azure", "kubernetes"] as const)(
    "reopens reviewed examples on %s after activation in the same tab",
    async (provider) => {
        const { h, view } = await panel(provider, false, true);
        const workspace = h.studio.workspace!;
        workspace.synthetic_only = true;
        workspace.artifacts = [savedExamples()];
        const initial = h.studio.managed.catalog!;
        initial.synthetic_only = true;
        initial.reviewed_sft_only = true;
        initial.customer_uploads = false;
        const active = {
            ...initial,
            available: true,
            customer_setup_only: undefined,
            synthetic_only: false,
            customer_uploads: true,
            training_options: [{ method: "sft", models: ["base"] }],
            workspace_policy: {
                tenant: workspace.tenant,
                workspace_role: "operator",
                synthetic_only: false,
                eval_suites: false,
            },
        };
        h.route = async (path) =>
            response(
                200,
                path.startsWith("/v1/managed-runs/catalog")
                    ? active
                    : { items: [] },
            );
        const refresh = view.getByRole("button", { name: "Refresh profile" });
        await refresh.click();
        await expect
            .element(view.getByText(/Reviewed company examples/))
            .toBeVisible();
        const current = h.studio.workspace!;
        const saved = savedUploads(current);
        expect(saved).toHaveLength(1);
        expect(savedIssue(saved[0], h.studio.managed.catalog!, current)).toBe(
            "",
        );
        expect(current.synthetic_only).toBe(false);
        expect(h.calls.map((c) => c.path)).toEqual([
            "/v1/managed-runs/catalog?include_workspace_policy=true",
            "/v1/managed-runs",
        ]);
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

it.each(["disconnect", "access", "catalog", "missing policy"] as const)(
    "ignores profile refresh after %s",
    async (change) => {
        const { h, view } = await panel("azure", false, true);
        const workspace = h.studio.workspace!;
        workspace.synthetic_only = true;
        const late = deferred<Response>();
        const now = h.studio.managed.catalog!;
        const next = {
            ...now,
            customer_setup_only: undefined,
            available: true,
            customer_uploads: true,
            synthetic_only: false,
            workspace_policy:
                change === "missing policy"
                    ? undefined
                    : {
                          tenant: workspace.tenant,
                          workspace_role: workspace.workspace_role,
                          synthetic_only: false,
                          eval_suites: false,
                      },
        };
        h.route = async (url) =>
            url.includes("catalog")
                ? late.wait()
                : response(200, { items: [] });
        const refresh = view.getByRole("button", { name: "Refresh profile" });
        await refresh.click();
        await until(() => late.requested);
        const managed = h.studio.managed;
        if (change === "disconnect") h.studio.disconnect(false);
        if (change === "access") workspace.workspace_role = "viewer";
        if (change === "catalog")
            managed.catalog = { ...now, project: "switched" };
        late.resolve(response(200, next));
        await expect.poll(() => managed.refreshingProfile).toBe(false);
        expect(workspace.synthetic_only).toBe(true);
        if (change !== "disconnect")
            expect(h.studio.managed.catalog!.available).toBe(false);
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);

const limits = {
    region: "us-east-1",
    instances: [
        { instance_type: "ml.g6.xlarge", training: 0, serving: 2 },
        {
            instance_type: "ml.g5.xlarge",
            training: "access_denied",
            serving: "unavailable",
        },
    ],
};
const rate = {
    hourly_usd: "2",
    instance_types: limits.instances.map((r) => r.instance_type),
};

it("shows independent applied quotas, zero, denied and unavailable on setup without launching", async () => {
    const { h, view, receipt, button } = await panel("aws", false, true);
    h.studio.managed.catalog!.compute_rate = rate;
    const reply = deferred<Response>();
    h.route = async () => reply.wait();
    const check = view.getByRole("button", { name: "Check GPU quotas" });
    await check.click();
    await until(() => reply.requested);
    await expect.element(button).toBeDisabled();
    reply.resolve(
        response(200, {
            ...receipt,
            customer_setup_only: true,
            gpu_quotas: limits,
        }),
    );
    const table = view.getByRole("table", {
        name: /SageMaker quotas · us-east-1/,
    });
    await expect.element(table).toBeVisible();
    for (const value of ["0", "2", "No access", "Unknown"]) {
        await expect
            .element(view.getByRole("cell", { name: value, exact: true }))
            .toBeVisible();
    }
    await expect.element(view.getByText(/A zero blocks/)).toBeVisible();
    await expect
        .element(view.getByText("servicequotas:GetServiceQuota"))
        .toBeVisible();
    await expect
        .element(view.getByRole("button", { name: "Copy policy command" }))
        .toBeVisible();
    const writes = writesOf(h.calls);
    expect(writes).toHaveLength(1);
    expect(writes[0].path).toBe(url);
    expect(JSON.parse(String(writes[0].options.body))).toEqual({
        gpu_quotas: true,
    });
    expect(
        new Headers(writes[0].options.headers).get("X-Faraday-Profile-SHA256"),
    ).toBe(pin);
    h.studio.managed.catalog!.customer_compute!.reference_suffix = "2468";
    await expect.element(table).not.toBeInTheDocument();
});

it("shows limits when model files are missing, and clears them on a model change", async () => {
    const { h, view, receipt } = await panel();
    const data = h.studio.managed.catalog!;
    data.compute_rate = rate;
    data.models = [
        { name: "base", kind: "causal-lm", methods: ["sft"] },
        { name: "rating", kind: "reward-model", methods: ["reward"] },
    ];
    h.route = async () =>
        response(200, {
            ...receipt,
            status: "model_unavailable",
            model_files: { model: "base", status: "unavailable" },
            gpu_quotas: limits,
        });
    await view.getByRole("button", { name: "Check GPU quotas" }).click();
    const table = view.getByRole("table", { name: /SageMaker quotas/ });
    await expect.element(table).toBeVisible();
    await expect
        .element(view.getByRole("alert"))
        .toHaveTextContent(/missing or incomplete/);
    expect(JSON.parse(String(writesOf(h.calls)[0].options.body))).toEqual({
        gpu_quotas: true,
        model: "base",
    });
    await view
        .getByRole("combobox", { name: "Model to check" })
        .selectOptions("rating");
    await expect.element(table).not.toBeInTheDocument();
});

it("drops stale, partial, wrong-region and unrecognized quota reports", async () => {
    const { h, view, receipt } = await panel();
    h.studio.managed.catalog!.compute_rate = {
        ...rate,
        gpu_rates: { region: "us-east-1", training: {}, serving: {} },
    };
    const check = view.getByRole("button", { name: "Check GPU quotas" });
    const table = view.getByRole("table", { name: /SageMaker quotas/ });
    h.route = async () => response(200, { ...receipt, gpu_quotas: limits });
    await check.click();
    await expect.element(table).toBeVisible();
    for (const bad of [
        undefined,
        { ...limits, region: "us-west-2" },
        { ...limits, instances: limits.instances.slice(1) },
        { ...limits, instances: limits.instances.slice().reverse() },
        {
            ...limits,
            instances: [
                { ...limits.instances[0], training: "internal-reason" },
                limits.instances[1],
            ],
        },
    ]) {
        h.route = async () => response(200, { ...receipt, gpu_quotas: bad });
        await check.click();
        await expect
            .element(view.getByText(/GPU quotas unverified/))
            .toBeVisible();
        await expect.element(table).not.toBeInTheDocument();
        await expect
            .element(view.getByText(/internal-reason/))
            .not.toBeInTheDocument();
    }
});

it.each(["aws", "azure", "gcp", "kubernetes"] as const)(
    "keeps quota reads off viewer and non-AWS %s panels",
    async (provider) => {
        const { h, view } = await panel(provider, provider === "aws");
        h.studio.managed.catalog!.compute_rate = rate;
        await expect
            .element(view.getByRole("button", { name: "Check GPU quotas" }))
            .not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);
