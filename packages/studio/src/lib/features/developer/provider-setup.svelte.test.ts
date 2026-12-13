import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FormHost from "#lib/components/studio/form-host.svelte";
import DetailHost from "#lib/shell/detail-host.svelte";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { studioContext } from "#lib/state/context.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import { openProviderSetup } from "./provider-setup.ts";
import { providerCatalog } from "./testing/fixtures.ts";

afterEach(() => {
    vi.restoreAllMocks();
    resetShell();
});

function show() {
    const h = connectHarness(createHarness());
    h.route = async (path, options) => {
        if (path === "/v1/providers") return h.response(200, providerCatalog());
        if (
            path === "/v1/providers/configuration" &&
            options.method === "POST"
        ) {
            const body = JSON.parse(String(options.body));
            return h.response(200, {
                ...body,
                targets: body.targets.map(
                    (target: Record<string, unknown>) => ({
                        base_url: "https://api.together.xyz/v1",
                        api_key_env: "TOGETHER_API_KEY",
                        ...target,
                    }),
                ),
            });
        }
        return h.normal(path);
    };
    const context = studioContext(h.studio);
    render(DetailHost, { context });
    render(FormHost, { context });
    return h;
}

const posted = (h: ReturnType<typeof show>) =>
    h.calls
        .filter((call) => call.path === "/v1/providers/configuration")
        .map((call) => JSON.parse(String(call.options.body)));

it("shows the chosen models and each provider's fields", async () => {
    const h = show();
    await openProviderSetup(h.studio);

    const form = page.getByRole("dialog", { name: "Set up model providers" });
    const reference = form.getByRole("group", { name: "Reference model" });
    const candidate = form.getByRole("group", { name: "Candidate 1" });
    await expect
        .element(reference.getByRole("combobox", { name: "Provider" }))
        .toHaveValue("together");
    await expect
        .element(
            reference.getByText(
                "Uses Together's OpenAI-compatible endpoint. Credential variable: TOGETHER_API_KEY.",
            ),
        )
        .toBeVisible();
    await expect
        .element(reference.getByRole("textbox", { name: "Base URL" }))
        .not.toBeInTheDocument();
    await expect
        .element(candidate.getByRole("textbox", { name: "Base URL" }))
        .toBeVisible();
    await expect
        .element(form.getByRole("group", { name: "Candidate 2" }))
        .not.toBeInTheDocument();

    await form
        .getByRole("combobox", { name: "Models to compare" })
        .selectOptions("3 models");
    await expect
        .element(form.getByRole("group", { name: "Candidate 2" }))
        .toBeVisible();

    await candidate
        .getByRole("combobox", { name: "Provider" })
        .selectOptions("Amazon Bedrock");
    await expect
        .element(candidate.getByRole("textbox", { name: "AWS region" }))
        .toBeVisible();
    await expect
        .element(candidate.getByRole("textbox", { name: "Base URL" }))
        .not.toBeInTheDocument();
});

it("reviews the configuration, downloads targets.json and edits the kept choices", async () => {
    const h = show();
    await openProviderSetup(h.studio);
    const form = page.getByRole("dialog", { name: "Set up model providers" });
    const reference = form.getByRole("group", { name: "Reference model" });
    const candidate = form.getByRole("group", { name: "Candidate 1" });
    await reference
        .getByRole("textbox", { name: "Model ID" })
        .fill("llama-70b");
    await reference
        .getByRole("textbox", { name: "Model revision" })
        .fill("2026-01");
    await candidate.getByRole("textbox", { name: "Model ID" }).fill("private");
    await candidate.getByRole("textbox", { name: "Model revision" }).fill("r7");
    await candidate
        .getByRole("textbox", { name: "Base URL" })
        .fill("https://model.example.com/v1");
    await form.getByRole("button", { name: "Review configuration" }).click();

    const detail = page.getByRole("dialog", {
        name: "Your comparison configuration",
    });
    await expect.element(detail).toBeVisible();
    expect(posted(h)[0]).toMatchObject({
        source_target: "reference",
        targets: [
            {
                name: "reference",
                provider: "together",
                model: "llama-70b",
                temperature: 0,
            },
            {
                name: "candidate-1",
                provider: "custom",
                base_url: "https://model.example.com/v1",
                api_key_env: "PRIVATE_MODEL_API_KEY",
            },
        ],
    });
    expect(posted(h)[0].targets[0]).not.toHaveProperty("base_url");
    await expect.element(detail.getByText("Ready to download")).toBeVisible();
    await expect
        .element(detail.getByText("reference · Reference"))
        .toBeVisible();
    await expect
        .element(
            detail.getByText("https://model.example.com/v1/chat/completions"),
        )
        .toBeVisible();
    await expect
        .element(detail.getByText("PRIVATE_MODEL_API_KEY", { exact: true }))
        .toBeVisible();

    await detail.getByRole("button", { name: "Download targets.json" }).click();
    expect(h.downloads.map((d) => d.filename)).toEqual(["targets.json"]);
    expect((await h.downloads[0].blob.text()).endsWith("}\n")).toBe(true);

    await detail.getByRole("button", { name: "Edit choices" }).click();
    await expect.element(detail).not.toBeInTheDocument();
    await expect
        .element(
            page
                .getByRole("dialog", { name: "Set up model providers" })
                .getByRole("group", { name: "Reference model" })
                .getByRole("textbox", { name: "Model ID" }),
        )
        .toHaveValue("llama-70b");
    expect(h.studio.providerConfiguration).toBeNull();
});
