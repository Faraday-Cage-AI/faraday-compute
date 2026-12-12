import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { openProviderSetup } from "#lib/features/developer/provider-setup.ts";
import { studioContext } from "#lib/state/context.ts";
import type { Detail } from "#lib/state/types.ts";
import { connectHarness, createHarness } from "#lib/test/studio-harness.ts";
import CompareHelpView from "./compare-help-view.svelte";
import { openCompareHelp } from "./open.ts";

vi.mock("#lib/features/developer/provider-setup.ts", () => ({
    openProviderSetup: vi.fn(async () => {}),
}));

afterEach(() => {
    vi.unstubAllGlobals();
    vi.mocked(openProviderSetup).mockClear();
});

function show(capabilityId?: string) {
    const h = connectHarness(createHarness());
    openCompareHelp(h.studio, capabilityId);
    render(CompareHelpView, {
        props: { detail: h.studio.detail as Detail },
        context: studioContext(h.studio),
    });
    return h;
}

const command = () => page.getByText(/uv run faraday learn compare/);

it("opens under its own key, with the lesson set when given", () => {
    const h = createHarness();
    openCompareHelp(h.studio, "cab0000001bb");
    expect(h.studio.detail).toEqual({
        key: "compare-help:cab0000001bb",
        title: "Compare model endpoints",
        label: "CLI workflow",
        view: "compare-help",
        params: { capability: "cab0000001bb" },
    });
    openCompareHelp(h.studio);
    expect(h.studio.detail).toEqual({
        key: "compare-help",
        title: "Compare model endpoints",
        label: "CLI workflow",
        view: "compare-help",
    });
});

it("fills the command with the lesson set ID", async () => {
    show("cab0000001bb");

    await expect
        .element(command())
        .toHaveTextContent(
            "uv run faraday learn compare cab0000001bb \\ suite.yaml targets.json --dry-run --max-requests 200",
        );
    expect(command().element().textContent).not.toContain("CAPABILITY_ID");
    await expect
        .element(
            page.getByText(
                "Choose the models, then preview a comparison against your independent test set. Each model is tested with and without the reviewed lessons.",
            ),
        )
        .toBeVisible();
    await expect
        .element(page.getByText(/The preview makes no model requests\./))
        .toBeVisible();
});

it("keeps the CAPABILITY_ID placeholder without a lesson set", async () => {
    show();

    await expect
        .element(command())
        .toHaveTextContent("uv run faraday learn compare CAPABILITY_ID");
});

it("opens the model provider setup", async () => {
    const h = show();

    await page.getByRole("button", { name: "Set up model providers" }).click();

    expect(openProviderSetup).toHaveBeenCalledWith(h.studio);
});

it("links the provider setup guide in a new tab", async () => {
    show();

    const link = page.getByRole("link", { name: /Provider setup guide/ });
    await expect
        .element(link)
        .toHaveAttribute(
            "href",
            "https://github.com/Faraday-Cage-AI/faraday-compute/blob/main/docs/provider-comparisons.md",
        );
    await expect.element(link).toHaveAttribute("target", "_blank");
    await expect.element(link).toHaveAttribute("rel", "noreferrer");
});
