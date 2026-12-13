import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import type { ClusterProfile } from "#lib/features/deployment/types.ts";
import {
    plan,
    profile,
    requested,
    sent,
} from "#lib/features/plans/testing/fixtures.ts";
import type { Plan } from "#lib/features/plans/types.ts";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import DeploymentPage from "./+page.svelte";

afterEach(() => {
    vi.unstubAllGlobals();
});

async function show(
    workspace: Record<string, unknown> = {},
    { plans = [] as Plan[], profiles = [] as ClusterProfile[] } = {},
) {
    const h = connectHarness(createHarness(), workspace);
    Object.assign(h.studio, { plans, profiles });
    let saved = profiles;
    h.route = async (url, options) => {
        if (url === "/v1/cluster/check")
            return h.response(200, {
                checks: [
                    {
                        name: "api_server",
                        status: "ok",
                        detail: "Reachable as operator",
                    },
                    {
                        name: "gpu_nodes",
                        status: "missing",
                        detail: "No GPU nodes found",
                    },
                ],
                inventory: { nodes: 3 },
            });
        if (url === "/v1/cluster/profiles" && options.method === "POST") {
            saved = [profile({ name: "new-setup" }, "pr0f2")];
            return h.response(200, saved[0]);
        }
        if (url === "/v1/cluster/profiles") return h.response(200, saved);
        if (url === "/v1/data/workspace")
            return h.response(200, { ...h.studio.workspace });
        if (url === "/v1/environments")
            return h.response(200, { items: [], errors: [] });
        return h.normal(url);
    };
    const context = studioContext(h.studio);
    render(DeploymentPage, { context });
    render(FormHost, { context });
    await expect
        .element(page.getByRole("group", { name: "Deployment actions" }))
        .toBeVisible();
    return h;
}

it("describes the page and shows the instance configuration", async () => {
    await show({
        cluster_configured: true,
        apply_enabled: false,
        network_policy_verified: true,
    });

    await expect
        .element(
            page.getByText(
                "Review cluster configuration, workload state and release gates.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByText("Configured", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Disabled", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Operator attested", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByText(
                "These settings do not verify GPU availability, storage, TLS or network isolation.",
            ),
        )
        .toBeVisible();
});

it("reports unconfigured settings as such", async () => {
    await show();

    await expect
        .element(page.getByText("Not configured", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Disabled", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Not attested", { exact: true }))
        .toBeVisible();
});

it("explains how to add a compute setup when there is none", async () => {
    await show();

    await expect
        .element(
            page.getByText(
                "Set FARADAY_KUBE_CONTEXT on your operator host, then add a setup. Credentials stay on that host.",
            ),
        )
        .toBeVisible();
});

it("lists saved compute setups as not verified", async () => {
    await show({}, { profiles: [profile()] });

    await expect
        .element(page.getByText("gpu-pool", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("kind-faraday · fast-ssd"))
        .toBeVisible();
    await expect
        .element(page.getByText("not verified", { exact: true }))
        .toBeVisible();
});

it("checks the cluster on request and shows each result", async () => {
    const h = await show();

    await page.getByRole("button", { name: "Check cluster" }).click();

    await expect
        .element(page.getByText("api server", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("Reachable as operator", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("gpu nodes", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("missing", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByRole("button", {
                name: "Inventory and remaining checks",
            }),
        )
        .toBeVisible();
    expect(requested(h, "/v1/cluster/check")).toBe(true);
});

it("saves a new compute setup", async () => {
    const h = await show({ cluster_context: "kind-faraday" });

    await page.getByRole("button", { name: "Add compute setup" }).click();
    const form = page.getByRole("dialog", { name: "Add compute setup" });
    await expect
        .element(
            form.getByText(
                "Saved for kind-faraday. This stores configuration only. It creates no cloud resources.",
            ),
        )
        .toBeVisible();
    await form.getByRole("textbox", { name: "Setup name" }).fill("new-setup");
    await form.getByRole("textbox", { name: "Storage class" }).fill("fast-ssd");
    await form
        .getByRole("textbox", { name: "Training image" })
        .fill(`registry/train@sha256:${"b".repeat(64)}`);
    await form.getByRole("button", { name: "Save setup" }).click();

    await expect.element(form).not.toBeInTheDocument();
    expect(sent(h, "/v1/cluster/profiles")).toMatchObject({
        name: "new-setup",
        storage_class: "fast-ssd",
        training_image: `registry/train@sha256:${"b".repeat(64)}`,
        weights_gib: 100,
        dataset_gib: 10,
        output_gib: 100,
    });
    expect(h.studio.notice.message).toBe("Compute setup saved.");
    await expect
        .element(page.getByText("new-setup", { exact: true }))
        .toBeVisible();
});

it("links the setup commands and lists every plan", async () => {
    const h = await show(
        {},
        {
            plans: [
                plan(),
                plan({
                    id: "5e7e000001cd",
                    spec: { kind: "model", name: "chat" },
                }),
            ],
        },
    );

    await expect
        .element(page.getByRole("link", { name: "Setup commands" }))
        .toHaveAttribute("href", "/studio/developer");
    await expect
        .element(
            page.getByRole("heading", { name: "Review → approve → submit" }),
        )
        .toBeVisible();
    await expect
        .element(page.getByRole("row").first())
        .toHaveTextContent(/^Name\s*Type\s*State\s*Created\s*Actions$/);
    await page.getByRole("button", { name: "Open chat" }).click();
    expect(h.studio.detail).toMatchObject({
        key: "plan:5e7e000001cd",
        label: "model plan",
    });
});

it("offers a serving plan when there are no plans", async () => {
    await show();

    await expect
        .element(page.getByRole("heading", { name: "No plans yet" }))
        .toBeVisible();
    await expect
        .element(page.getByRole("button", { name: "Create plan" }))
        .toBeVisible();
});

it("renders untrusted compute setups and cluster check results as text", async () => {
    const h = await show(
        {},
        {
            profiles: [
                profile({
                    name: "<b>pool</b>",
                    context: "<img src=x onerror=alert(1)>",
                    storage_class: "<i>ssd</i>",
                }),
            ],
        },
    );
    const route = h.route;
    h.route = async (url, options) =>
        url === "/v1/cluster/check"
            ? h.response(200, {
                  checks: [
                      {
                          name: "<u>nodes</u>",
                          status: "<b>ok</b>",
                          detail: "<img src=y onerror=alert(2)> unreachable",
                      },
                  ],
              })
            : route(url, options);

    await expect
        .element(page.getByText("<b>pool</b>", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByText("<img src=x onerror=alert(1)> · <i>ssd</i>", {
                exact: true,
            }),
        )
        .toBeVisible();
    await page.getByRole("button", { name: "Check cluster" }).click();
    await expect
        .element(page.getByText("<u>nodes</u>", { exact: true }))
        .toBeVisible();
    await expect
        .element(page.getByText("<b>ok</b>", { exact: true }))
        .toBeVisible();
    await expect
        .element(
            page.getByText("<img src=y onerror=alert(2)> unreachable", {
                exact: true,
            }),
        )
        .toBeVisible();
    expect(document.querySelector("li b, li i, li u, li img")).toBeNull();
});
