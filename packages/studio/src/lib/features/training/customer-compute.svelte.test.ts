import { expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { createHarness, connectHarness } from "#lib/test/studio-harness.ts";
import CustomerCompute from "./customer-compute.svelte";
import { connectCommand, profileTemplate } from "./customer-compute.ts";
import { trainingProfile } from "./managed.ts";
import {
    savedExamples,
    sagemakerCatalog,
    writesOf,
} from "./testing/fixtures.ts";

it("offers only reviewed projects and pins the selected project for both operator commands", async () => {
    const h = connectHarness(createHarness());
    const row = savedExamples();
    Object.assign(h.studio.workspace!, {
        tenant: "demo",
        artifacts: [
            row,
            { ...row, id: "a".repeat(64) },
            { ...row, project: "unreviewed", reviewed_upload: false },
            { ...row, project: "bad input" },
        ],
    });
    const view = await render(CustomerCompute, {
        context: studioContext(h.studio),
    });
    await view.getByText("Bring your own compute").click();
    const projects = view.getByRole("combobox", {
        name: "Project for training",
    });
    expect((projects.element() as HTMLSelectElement).options.length).toBe(2);
    await projects.selectOptions("orders");
    await expect
        .element(view.getByText(/--project orders.*--check-local/))
        .toBeVisible();
    await view.getByRole("radio", { name: "Connect operator" }).click();
    await expect
        .element(view.getByText(/--project orders.*--out/))
        .toBeVisible();
    expect(JSON.parse(profileTemplate("aws", "demo", "orders")).project).toBe(
        "orders",
    );
    expect(connectCommand("aws", "home", "demo", "local", "bad; id")).toBe("");
    expect(() => profileTemplate("aws", "demo", "bad; id")).toThrow();
    h.studio.workspace!.artifacts = [];
    await expect
        .element(view.getByText(/Saved projects changed/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

const pin = "a".repeat(64);
const owner = {
    owner: "customer",
    workspace: "home",
    provider: "aws",
    reference_suffix: "1234",
} as const;

it("prepares a workspace-specific operator command without changing any destination", async () => {
    const h = connectHarness(createHarness());
    Object.assign(h.studio.workspace!, { tenant: "demo" });
    const view = await render(CustomerCompute, {
        context: studioContext(h.studio),
    });
    await view.getByText("Bring your own compute").click();
    await expect
        .element(
            view.getByText(/--provider aws --workspace home --tenant demo/),
        )
        .toBeVisible();
    await expect.element(view.getByText(/--check-local/)).toBeVisible();
    await expect.element(view.getByText(/--out/)).not.toBeInTheDocument();
    await view.getByRole("radio", { name: "Connect operator" }).click();
    await expect
        .element(view.getByText(/--out .\/customer.json/))
        .toBeVisible();
    await expect
        .element(view.getByText(/--check-local/))
        .not.toBeInTheDocument();
    await view.getByText(/Add GPU prices/).click();
    await expect
        .element(
            view.getByText(
                "faraday managed rates ./profile.json --template ./rates.json",
            ),
        )
        .toBeVisible();
    await expect
        .element(view.getByText(/export FARADAY_SAGEMAKER_RATES/))
        .toBeVisible();
    await view.getByRole("radio", { name: /Azure/ }).click();
    await expect
        .element(view.getByText(/Add GPU prices/))
        .not.toBeInTheDocument();
    await expect
        .element(view.getByText(/--provider azure --account/))
        .toBeVisible();
    await expect.element(view.getByText(/--check-local/)).toBeVisible();
    await expect
        .element(view.getByText("FARADAY_NETWORK_POLICY_VERIFIED"))
        .toBeVisible();
    await expect.element(view.getByText(/--out/)).not.toBeInTheDocument();
    await view.getByRole("radio", { name: /Google Cloud/ }).click();
    await expect
        .element(view.getByText(/--provider gcp --account/))
        .toBeVisible();
    await view.getByRole("radio", { name: /Kubernetes/ }).click();
    await expect
        .element(view.getByText(/--provider kubernetes --workspace/))
        .toBeVisible();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it.each(["operator", "viewer"] as const)(
    "shows reviewed prices and limits setup for the connected %s",
    async (role) => {
        const h = connectHarness(createHarness());
        h.studio.workspace!.workspace_role = role;
        h.studio.managed.catalog = sagemakerCatalog({
            compute: { profile_sha256: pin },
            customer_compute: owner,
        });
        const view = await render(CustomerCompute, {
            context: studioContext(h.studio),
        });
        await view.getByText(/AWS SageMaker · Account ending in 1234/).click();
        await expect
            .element(
                view.getByText(/Your provider determines which credits apply/),
            )
            .toBeVisible();
        await expect
            .element(view.getByText(/faraday managed connect/))
            .not.toBeInTheDocument();
        if (role === "viewer") {
            await expect
                .element(view.getByText(/GPU prices missing/))
                .not.toBeInTheDocument();
            await expect
                .element(view.getByText(/faraday managed rates/))
                .not.toBeInTheDocument();
            await expect
                .element(view.getByText(/FARADAY_SAGEMAKER_RATES/))
                .not.toBeInTheDocument();
        } else {
            await view.getByText("GPU prices missing").click();
            await expect
                .element(
                    view.getByText(
                        "faraday managed rates ./customer.json --template ./rates.json",
                    ),
                )
                .toBeVisible();
        }
        h.studio.managed.catalog = sagemakerCatalog({
            compute: { profile_sha256: pin },
            customer_compute: owner,
            compute_rate: {
                hourly_usd: "2",
                gpu_rates: {
                    reviewed_on: "2026-12-01",
                    training: { "ml.g6.xlarge": "1.127" },
                    serving: { "ml.g6.xlarge": "1.1267" },
                },
            },
        });
        await expect.element(view.getByText("GPU prices loaded")).toBeVisible();
        if (role === "viewer")
            await view.getByText("GPU prices loaded").click();
        await expect
            .element(view.getByText(/Reviewed 2026-12-01/))
            .toBeVisible();
        await expect
            .element(
                view.getByText(
                    /ml\.g6\.xlarge · Training \$1\.127\/h · Serving \$1\.1267\/h/,
                ),
            )
            .toBeVisible();
        await expect
            .element(view.getByText(/--template/))
            .not.toBeInTheDocument();
        expect(writesOf(h.calls)).toHaveLength(0);
    },
);
it("refuses missing and changed payer information even on an otherwise matching quote", () => {
    const catalog = sagemakerCatalog({
        compute: { profile_sha256: pin },
        customer_compute: owner,
    });
    const quote = { customer_compute: owner, profile_sha256: pin };
    expect(trainingProfile(catalog, quote)).toBe(pin);
    expect(() => trainingProfile(catalog, { profile_sha256: pin })).toThrow(
        /Compute settings/,
    );
    expect(() =>
        trainingProfile(catalog, {
            ...quote,
            customer_compute: { ...owner, reference_suffix: "4567" },
        }),
    ).toThrow(/Compute settings/);
    expect(() =>
        trainingProfile({ ...catalog, customer_compute: undefined }, quote),
    ).toThrow(/Compute settings/);
});
it("validates workspace and tenant before putting them in a shell command", () => {
    expect(connectCommand("aws", "home", "demo; id")).toBe("");
    expect(connectCommand("azure", "home && echo", "demo")).toBe("");
    expect(connectCommand("gcp", "ws-1234567890abcdef", "demo")).toBe("");
    expect(
        connectCommand("aws", "ws-1234567890abcdef", "ws-1234567890abcdef"),
    ).toContain("--workspace ws-1234567890abcdef");
});

it("opens with no provisioned GPUs or upload permissions in either template", () => {
    const aws = JSON.parse(profileTemplate("aws", "demo"));
    expect(aws.tenant).toBe("demo");
    expect(aws.compute.aws.synthetic_only).toBe(true);
    expect(aws.max_reserved_usd).toBe("REPLACE_SPEND_LIMIT");
    for (const cloud of ["azure", "gcp", "kubernetes"] as const) {
        const k = JSON.parse(profileTemplate(cloud, "demo"));
        expect(k.compute.backend).toBe("kubernetes");
        expect(k.compute.network_policy_verified).toBe(false);
        expect(k.compute.kubernetes_customer_uploads).toBe(false);
        expect(k.compute.aws).toBeUndefined();
    }
});
