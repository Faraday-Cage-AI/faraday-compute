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

it("requires a fresh company data choice when switching project or provider", async () => {
    const h = connectHarness(createHarness());
    Object.assign(h.studio.workspace!, {
        tenant: "demo",
        artifacts: [savedExamples()],
    });
    const view = await render(CustomerCompute, {
        context: studioContext(h.studio),
    });
    await view.getByText("Bring your own compute").click();
    const optIn = view.getByRole("checkbox", {
        name: "Allow reviewed company examples",
    });
    await expect.element(optIn).not.toBeChecked();
    await optIn.click();
    await expect
        .element(view.getByText(/init-profile.*--reviewed-sft/))
        .toBeVisible();
    await expect
        .element(view.getByText("Set up manually"))
        .not.toBeInTheDocument();
    await view.getByRole("radio", { name: "Check file" }).click();
    await expect
        .element(view.getByText(/--reviewed-sft --check-local/))
        .toBeVisible();
    await view.getByRole("radio", { name: "Connect operator" }).click();
    await expect.element(view.getByText(/--reviewed-sft --out/)).toBeVisible();
    await view
        .getByRole("combobox", { name: "Project for training" })
        .selectOptions("orders");
    await expect.element(optIn).not.toBeChecked();
    await optIn.click();
    await view.getByRole("radio", { name: /Azure/ }).click();
    await expect.element(optIn).not.toBeChecked();
    await expect
        .element(view.getByText(/--reviewed-sft/))
        .not.toBeInTheDocument();
    expect(writesOf(h.calls)).toHaveLength(0);
});

it("offers reviewed projects and pins the selection for all three operator commands", async () => {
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
    const manual = view.getByText("Set up manually");
    await expect.element(manual).toBeVisible();
    await manual.click();
    await expect
        .element(view.getByRole("button", { name: "Download profile.json" }))
        .toBeVisible();
    await manual.click();
    await projects.selectOptions("orders");
    await expect
        .element(
            view.getByText(
                "faraday managed init-profile --provider aws --workspace home --tenant demo --project orders",
            ),
        )
        .toBeVisible();
    await view.getByRole("radio", { name: "Check file" }).click();
    await expect
        .element(view.getByText(/--project orders.*--check-local/))
        .toBeVisible();
    await view.getByRole("radio", { name: "Connect operator" }).click();
    await expect
        .element(view.getByText(/--project orders.*--out/))
        .toBeVisible();
    await projects.selectOptions("");
    await expect
        .element(view.getByRole("radio", { name: "Create profile" }))
        .toBeChecked();
    await expect
        .element(view.getByText(/--project orders/))
        .not.toBeInTheDocument();
    await projects.selectOptions("orders");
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

it.each([
    ["aws", ""],
    ["azure", ' --account "$AZURE_SUBSCRIPTION_ID"'],
    ["gcp", ' --account "$GOOGLE_CLOUD_PROJECT"'],
    ["kubernetes", ""],
] as const)(
    "creates a local command for %s without cloud credentials or activation",
    (provider, account) => {
        const id = "ws-1234567890abcdef";
        expect(connectCommand(provider, id, id, "create", "inventory")).toBe(
            "faraday managed init-profile --provider " +
                provider +
                account +
                " --workspace " +
                id +
                " --tenant " +
                id +
                " --project inventory",
        );
        expect(connectCommand(provider, id, "demo", "create", "orders")).toBe(
            "",
        );
        expect(connectCommand(provider, id, id, "create", "orders & id")).toBe(
            "",
        );
    },
);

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
    await expect
        .element(view.getByRole("radio", { name: "Create profile" }))
        .toBeChecked();
    await expect
        .element(
            view.getByRole("button", {
                name: "Copy command to create profile",
            }),
        )
        .toBeVisible();
    await view.getByRole("radio", { name: "Check file" }).click();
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
    await expect
        .element(view.getByRole("radio", { name: "Create profile" }))
        .toBeChecked();
    await expect
        .element(
            view.getByRole("button", {
                name: "Copy command to create profile",
            }),
        )
        .toBeVisible();
    await view.getByRole("radio", { name: "Check file" }).click();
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
it.each(["azure", "gcp", "kubernetes"] as const)(
    "checks the bound %s budget in setup before enabling jobs",
    async (provider) => {
        const h = connectHarness(createHarness());
        h.studio.workspace!.workspace_role = "operator";
        h.studio.managed.catalog = sagemakerCatalog({
            execution: "kubernetes",
            project: "orders",
            available: false,
            customer_setup_only: true,
            customer_compute: { ...owner, workspace: "home", provider },
            compute: { profile_sha256: pin, serve_saved: true },
            minimum_text_compute_usd: "0.060000",
            compute_allowance: {
                available_usd: "5.000000",
                active_runs: 0,
                max_active_runs: 1,
            },
            minimum_text_budget_blocks: [
                {
                    reason: "project",
                    required_usd: "0.060000",
                    available_usd: "0.010000",
                    shortfall_usd: "0.050000",
                    over_limit_usd: "0.000000",
                },
            ],
        });
        const view = await render(CustomerCompute, {
            context: studioContext(h.studio),
        });
        const info = view.getByRole("complementary", {
            name: "Training budget",
        });
        await expect.element(info).toBeVisible();
        await expect
            .element(info)
            .toHaveTextContent("Monthly project budget · orders · $0.05 short");
        await expect
            .element(view.getByText(/Training and serving are off/))
            .toBeVisible();
        h.studio.managed.catalog!.minimum_text_budget_blocks = [];
        await expect.element(info).not.toBeInTheDocument();
        const estimate = view.getByText(
            /Minimum compute hold for training and evaluation/,
        );
        await expect.element(estimate).toHaveTextContent("$0.06");
        h.studio.managed.catalog!.customer_compute!.workspace =
            "ws-1234567890abcdef";
        await expect.element(estimate).not.toBeInTheDocument();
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

it("keeps AWS pair approval scoped to one project and all three setup commands", async () => {
    const h = connectHarness(createHarness());
    Object.assign(h.studio.workspace!, {
        tenant: "demo",
        artifacts: [savedExamples()],
    });
    const view = await render(CustomerCompute, {
        context: studioContext(h.studio),
    });
    await view.getByText("Bring your own compute").click();
    const uploads = view.getByRole("checkbox", {
        name: "Allow reviewed company examples",
    });
    const pairs = view.getByRole("checkbox", {
        name: "Include rejected replies for DPO",
    });
    await expect.element(pairs).not.toBeInTheDocument();
    await uploads.click();
    await expect.element(pairs).not.toBeChecked();
    await pairs.click();
    await expect
        .element(view.getByText(/init-profile.*--reviewed-dpo/))
        .toBeVisible();
    await expect
        .element(view.getByText(/--reviewed-sft/))
        .not.toBeInTheDocument();
    await view.getByRole("radio", { name: "Check file" }).click();
    await expect
        .element(view.getByText(/--reviewed-dpo --check-local/))
        .toBeVisible();
    await view.getByRole("radio", { name: "Connect operator" }).click();
    await expect.element(view.getByText(/--reviewed-dpo --out/)).toBeVisible();
    await pairs.click();
    await expect
        .element(view.getByText(/init-profile.*--reviewed-sft/))
        .toBeVisible();
    await pairs.click();
    await view
        .getByRole("combobox", { name: "Project for training" })
        .selectOptions("orders");
    await expect.element(uploads).not.toBeChecked();
    await expect.element(pairs).not.toBeInTheDocument();
    await uploads.click();
    await expect.element(pairs).not.toBeChecked();
    await pairs.click();
    await view.getByRole("radio", { name: /Azure/ }).click();
    await uploads.click();
    await expect.element(pairs).not.toBeInTheDocument();
    await expect
        .element(view.getByText(/--reviewed-dpo/))
        .not.toBeInTheDocument();
    expect(
        connectCommand("gcp", "home", "demo", "create", "orders", "dpo"),
    ).toBe("");
    expect(writesOf(h.calls)).toHaveLength(0);
});
