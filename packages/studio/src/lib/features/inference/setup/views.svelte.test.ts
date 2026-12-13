import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import { providerCatalog } from "#lib/features/developer/testing/fixtures.ts";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { openInferenceSetup, openInferenceSetups } from "../open.ts";
import { reviewSetup, setupState, showSavedSetup } from "./setup.ts";
import type { SetupRecord } from "./types.ts";
import {
    bedrockConfig,
    customConfig,
    setupBudget,
    setupId,
    setupRecord,
} from "./testing/fixtures.ts";

afterEach(() => {
    vi.restoreAllMocks();
    resetShell();
});

interface Options {
    save?: "success" | "lost";
    list?: SetupRecord[];
    catalog?: "ok" | "fail";
}

function show({ save = "success", list = [], catalog = "ok" }: Options = {}) {
    const h = connectHarness(createHarness());
    h.route = async (path, options) => {
        if (path === "/v1/providers")
            return catalog === "ok"
                ? h.response(200, providerCatalog())
                : h.response(503, { detail: "Catalog unavailable" });
        if (path === "/v1/inference/budgets")
            return h.response(200, [setupBudget()]);
        if (path === "/v1/inference/configuration") {
            const body = JSON.parse(String(options.body));
            return h.response(200, {
                ...body,
                base_url: `https://bedrock-runtime.${body.region}.amazonaws.com`,
                api_key_env: null,
                aws: { service: "bedrock", ...body.aws },
            });
        }
        if (path === "/v1/inference/setups" && options.method === "POST") {
            if (save === "lost") throw new Error("disconnected");
            const body = JSON.parse(String(options.body));
            return h.response(
                201,
                setupRecord({ id: body.id, config: body.config }),
            );
        }
        if (path === "/v1/inference/setups")
            return h.response(200, { items: list, errors: [] });
        if (path === `/v1/inference/setups/${setupId}`)
            return h.response(200, list[0] ?? setupRecord());
        return h.normal(path);
    };
    const context = studioContext(h.studio);
    render(DetailHost, { context });
    render(FormHost, { context });
    return h;
}

const posted = (h: ReturnType<typeof show>, path: string) =>
    h.calls
        .filter((call) => call.path === path && call.options.method === "POST")
        .map((call) => JSON.parse(String(call.options.body)));

it("Add endpoint opens the AWS-first form, reviews and saves a Bedrock setup", async () => {
    const h = show();
    openInferenceSetup(h.studio);

    const form = page.getByRole("dialog", {
        name: "Add an inference endpoint",
    });
    await expect
        .element(form.getByRole("combobox", { name: "Provider" }))
        .toHaveValue("bedrock");
    await expect
        .element(form.getByText(/Uses the host's AWS identity/))
        .toBeVisible();
    await expect
        .element(form.getByRole("textbox", { name: "Base URL" }))
        .not.toBeInTheDocument();
    await expect
        .element(
            form.getByRole("textbox", { name: "Credential variable name" }),
        )
        .not.toBeInTheDocument();
    await expect
        .element(form.getByRole("combobox", { name: "Inference budget" }))
        .toHaveValue("");

    await form
        .getByRole("combobox", { name: "Model routing" })
        .selectOptions("Reviewed region group");
    await expect
        .element(form.getByRole("textbox", { name: "Inference profile ID" }))
        .toBeVisible();
    await form
        .getByRole("combobox", { name: "Model routing" })
        .selectOptions("One AWS region");

    await form
        .getByRole("textbox", { name: "Endpoint name" })
        .fill("claude-orders");
    await form
        .getByRole("combobox", { name: "Inference budget" })
        .selectOptions("pilot · $20.00 available");
    await form
        .getByRole("textbox", { name: "AWS account ID" })
        .fill("123456789012");
    await form
        .getByRole("textbox", { name: "Model ID" })
        .fill("anthropic.claude-sonnet-4-6");
    await form.getByRole("textbox", { name: "Model revision" }).fill("2026-01");
    await form.getByRole("textbox", { name: "AWS region" }).fill("us-east-1");
    await form
        .getByRole("textbox", { name: "Data permission reference" })
        .fill("Synthetic only");
    await form.getByRole("button", { name: "Review endpoint" }).click();

    const review = page.getByRole("dialog", { name: "Review model setup" });
    await expect.element(review).toBeVisible();
    await expect
        .element(review.getByText("Not yet confirmed saved"))
        .toBeVisible();
    expect(posted(h, "/v1/inference/configuration")[0]).toMatchObject({
        name: "claude-orders",
        provider: "bedrock",
        budget: "pilot",
        region: "us-east-1",
        aws: {
            account_id: "123456789012",
            region: "us-east-1",
            bedrock_api: "converse",
        },
    });
    await expect
        .element(review.getByText("AWS IAM · 123456789012 · us-east-1"))
        .toBeVisible();
    await expect
        .element(
            review.getByText(
                "Regional AWS endpoint; private route not required",
            ),
        )
        .toBeVisible();
    expect(posted(h, "/v1/inference/setups")).toHaveLength(0);
    await expect
        .element(review.getByRole("button", { name: "Edit choices" }))
        .toBeVisible();

    await review.getByRole("button", { name: "Save setup" }).click();
    const saved = page.getByRole("dialog", { name: "claude-orders" });
    await expect.element(saved).toBeVisible();
    const [body] = posted(h, "/v1/inference/setups");
    expect(body.id).toBe(setupState(h.studio).setupRecord?.id);
    expect(body.config.name).toBe("claude-orders");
    await expect
        .element(saved.getByText("Saved model setup · Version 1"))
        .toBeVisible();
    await expect
        .element(saved.getByText("Awaiting host approval"))
        .toBeVisible();
    await expect
        .element(saved.getByText(/--expected-digest a{64} --approve$/))
        .toBeVisible();
    await expect
        .element(saved.getByRole("button", { name: "Copy approval command" }))
        .toBeVisible();
    await expect
        .element(saved.getByRole("button", { name: "Withdraw setup" }))
        .toBeVisible();

    await saved
        .getByRole("button", { name: "Configuration and manual setup" })
        .click();
    await saved.getByRole("button", { name: "Download endpoint.json" }).click();
    expect(h.downloads.map((d) => d.filename)).toEqual(["endpoint.json"]);
    expect(JSON.parse(await h.downloads[0].blob.text()).name).toBe(
        "claude-orders",
    );
    await expect
        .element(saved.getByRole("button", { name: "Review AWS access plan" }))
        .toBeVisible();
});

it("a lost save offers the same save again and a check, not new choices", async () => {
    const h = show({ save: "lost" });
    reviewSetup(h.studio, customConfig());
    const review = page.getByRole("dialog", { name: "Review model setup" });
    await review.getByRole("button", { name: "Save setup" }).click();
    await expect
        .element(review.getByText(/The save was not confirmed/))
        .toBeVisible();
    await expect
        .element(review.getByRole("button", { name: "Retry same save" }))
        .toBeVisible();
    await expect
        .element(review.getByRole("button", { name: "Check save" }))
        .toBeVisible();
    await expect
        .element(review.getByRole("button", { name: "Edit choices" }))
        .not.toBeInTheDocument();

    await review.getByRole("button", { name: "Retry same save" }).click();
    await expect
        .element(review.getByRole("button", { name: "Retry same save" }))
        .toBeEnabled();
    const [first, second] = posted(h, "/v1/inference/setups");
    expect(second).toEqual(first);
});

it("registered and withdrawn setups offer no approval command", async () => {
    const h = show();
    showSavedSetup(h.studio, setupRecord({ status: "registered" }));
    let saved = page.getByRole("dialog", { name: "orders" });
    await expect
        .element(saved.getByRole("button", { name: "Use this endpoint" }))
        .toBeVisible();
    await expect
        .element(saved.getByText("Registered", { exact: true }))
        .toBeVisible();
    await expect.element(saved.getByText(/--approve/)).not.toBeInTheDocument();
    await expect
        .element(saved.getByRole("button", { name: "Withdraw setup" }))
        .not.toBeInTheDocument();
    await expect
        .element(saved.getByText("MODEL_KEY", { exact: true }))
        .toBeVisible();

    showSavedSetup(
        h.studio,
        setupRecord({
            id: "3ab13cd2-18c8-41f4-9b46-ecfe65a9ea33",
            status: "withdrawn",
            registration_blocker: null,
        }),
    );
    saved = page.getByRole("dialog", { name: "orders" });
    await expect
        .element(saved.getByText(/old approval command will fail/))
        .toBeVisible();
    await expect.element(saved.getByText(/--approve/)).not.toBeInTheDocument();
    await expect
        .element(saved.getByRole("button", { name: "Edit setup" }))
        .not.toBeInTheDocument();
});

it("shows a converse region group with every destination and the budget", async () => {
    const h = show();
    const config = bedrockConfig();
    config.aws!.inference_profile = {
        identifier: "us.anthropic.claude-sonnet-4-6",
        destination_regions: ["us-east-1", "us-east-2", "us-west-2"],
    };
    showSavedSetup(
        h.studio,
        setupRecord({
            config,
            budget: setupBudget(),
            registration_blocker: "The selected budget does not exist.",
        }),
    );
    const saved = page.getByRole("dialog", { name: "claude-orders" });
    await expect
        .element(saved.getByText("us-east-1, us-east-2, us-west-2"))
        .toBeVisible();
    await expect
        .element(saved.getByText("Review required before requests"))
        .toBeVisible();
    await expect
        .element(saved.getByText(/\$20\.00 available of \$25\.00/))
        .toBeVisible();
    await expect
        .element(saved.getByText("The selected budget does not exist."))
        .toBeVisible();
});

it("Saved setups lists each setup and opens it", async () => {
    const h = show({ list: [setupRecord()] });
    openInferenceSetups(h.studio);
    const list = page.getByRole("dialog", { name: "Saved setups" });
    await expect
        .element(list.getByRole("button", { name: "orders" }))
        .toBeVisible();
    await expect
        .element(list.getByText("Awaiting host approval"))
        .toBeVisible();
    await expect.element(list.getByText("Version 1")).toBeVisible();
    await list.getByRole("button", { name: "orders" }).click();
    await expect
        .element(page.getByRole("dialog", { name: "orders" }))
        .toBeVisible();
    expect(setupState(h.studio).setupRecord?.id).toBe(setupId);
});

it("Saved setups explains an empty list and starts a new setup", async () => {
    const h = show();
    openInferenceSetups(h.studio);
    const list = page.getByRole("dialog", { name: "Saved setups" });
    await expect
        .element(list.getByRole("heading", { name: "Set up your first model" }))
        .toBeVisible();
    await list.getByRole("button", { name: "New setup" }).click();
    await expect
        .element(
            page.getByRole("dialog", { name: "Add an inference endpoint" }),
        )
        .toBeVisible();
});

it("a failed catalog read stays in the setup view with a retry", async () => {
    const h = show({ catalog: "fail" });
    openInferenceSetup(h.studio);
    const view = page.getByRole("dialog", { name: "Add endpoint" });
    await expect
        .element(view.getByText("Endpoint setup could not be opened."))
        .toBeVisible();
    await expect.element(view.getByText("Catalog unavailable")).toBeVisible();
    await expect
        .element(view.getByRole("button", { name: "Try again" }))
        .toBeVisible();
});

it("an imported capture policy is edited as the complete JSON", async () => {
    const h = show();
    showSavedSetup(
        h.studio,
        setupRecord({
            config: {
                ...customConfig(),
                trace: { consent: { fields: ["input"], retention_days: 7 } },
            },
        }),
    );
    const saved = page.getByRole("dialog", { name: "orders" });
    await expect
        .element(saved.getByText("Selected content: input. Kept for 7 days."))
        .toBeVisible();
    await saved.getByRole("button", { name: "Edit setup" }).click();
    const editor = page.getByRole("dialog", {
        name: "Edit saved configuration",
    });
    const json = editor.getByRole("textbox", { name: "Endpoint JSON" });
    await expect
        .poll(() => (json.element() as HTMLTextAreaElement).value)
        .toMatch(/"retention_days": 7/);
    await editor.getByRole("button", { name: "Review changes" }).click();
    const review = page.getByRole("dialog", { name: "Review model setup" });
    await expect.element(review).toBeVisible();
    expect(setupState(h.studio).setupSave?.expected_digest).toBe(
        "a".repeat(64),
    );
    expect(setupState(h.studio).setupSave?.id).toBe(setupId);
});
