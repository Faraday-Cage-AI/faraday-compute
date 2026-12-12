import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import CodeCard from "#lib/components/studio/code-card.svelte";
import { studioContext } from "#lib/state/context.ts";
import { createHarness } from "#lib/test/studio-harness.ts";

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

const props = {
    title: "Install",
    description: "Run this in a shell.",
    code: "pip install faraday <latest>",
};

it("shows the title, description and code as text", async () => {
    const h = createHarness();
    const screen = await render(CodeCard, {
        props,
        context: studioContext(h.studio),
    });

    await expect
        .element(screen.getByRole("heading", { name: "Install" }))
        .toBeVisible();
    await expect
        .element(screen.getByText("Run this in a shell."))
        .toBeVisible();
    expect(screen.container.querySelector("pre")?.textContent).toBe(props.code);
});

it("copies the code and notifies", async () => {
    const h = createHarness();
    const writeText = vi
        .spyOn(navigator.clipboard, "writeText")
        .mockResolvedValue(undefined);
    await render(CodeCard, { props, context: studioContext(h.studio) });

    await page.getByRole("button", { name: "Copy Install" }).click();

    await expect.poll(() => h.studio.notice.message).toBe("Command copied.");
    expect(writeText).toHaveBeenCalledWith(props.code);
    expect(h.studio.notice.error).toBe(false);
});

it("notifies the error when the clipboard refuses", async () => {
    const h = createHarness();
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValue(
        new Error("Clipboard blocked."),
    );
    await render(CodeCard, {
        props: {
            ...props,
            copyLabel: "Copy snippet",
            copied: "Snippet copied.",
        },
        context: studioContext(h.studio),
    });

    await page.getByRole("button", { name: "Copy snippet Install" }).click();

    await expect.poll(() => h.studio.notice.message).toBe("Clipboard blocked.");
    expect(h.studio.notice.error).toBe(true);
});
