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
import { sagemakerCatalog, writesOf } from "./testing/fixtures.ts";
import CustomerCompute from "./customer-compute.svelte";
import { displayAccount, type CloudName } from "./customer-compute.ts";

const pin = "a".repeat(64);
const url = "/v1/managed-runs/verify-connection";

async function panel(provider: CloudName = "aws", viewer = false) {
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
    await view.getByText(displayAccount(owner)).click();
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
    ]) {
        h.route = async () => response(200, { ...receipt, ...mismatch });
        await button.click();
        await expect
            .element(view.getByText(/Connection unverified/))
            .toBeVisible();
    }
});

it("keeps live provider reads unavailable to a viewer", async () => {
    const { h, button } = await panel("aws", true);
    await expect.element(button).not.toBeInTheDocument();
    expect(h.calls).toHaveLength(0);
});
