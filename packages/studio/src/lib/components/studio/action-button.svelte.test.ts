import { createRawSnippet } from "svelte";
import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import ActionButton from "#lib/components/studio/action-button.svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    connectHarness,
    createHarness,
    deferred,
} from "#lib/test/studio-harness.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

const label = (text: string) =>
    createRawSnippet(() => ({ render: () => `<span>${text}</span>` }));

it("runs the action and stays disabled until it settles", async () => {
    const h = connectHarness(createHarness());
    const gate = deferred<void>();
    const action = vi.fn(() => gate.wait());
    await render(ActionButton, {
        props: { action, children: label("Check cluster") },
        context: studioContext(h.studio),
    });
    const button = page.getByRole("button", { name: "Check cluster" });

    await button.click();

    await expect.element(button).toBeDisabled();
    await expect.element(button).toHaveAttribute("aria-busy", "true");
    expect(action).toHaveBeenCalledTimes(1);
    gate.resolve();
    await expect.element(button).toBeEnabled();
    await expect.element(button).not.toHaveAttribute("aria-busy");
});

it("shows a failed action's message as an error notice", async () => {
    const h = connectHarness(createHarness());
    await render(ActionButton, {
        props: {
            action: () => Promise.reject(new Error("Cluster check failed.")),
            children: label("Check cluster"),
        },
        context: studioContext(h.studio),
    });

    await page.getByRole("button", { name: "Check cluster" }).click();

    await expect
        .poll(() => h.studio.notice.message)
        .toBe("Cluster check failed.");
    expect(h.studio.notice.error).toBe(true);
    await expect
        .element(page.getByRole("button", { name: "Check cluster" }))
        .toBeEnabled();
});

it("asks for a connection instead of running the action", async () => {
    const h = createHarness();
    h.studio.checkingSession = false;
    const action = vi.fn();
    await render(ActionButton, {
        props: { action, children: label("Check cluster") },
        context: studioContext(h.studio),
    });

    await page.getByRole("button", { name: "Check cluster" }).click();

    await expect.poll(() => h.studio.connectDialogOpen).toBe(true);
    expect(action).not.toHaveBeenCalled();
});

it("runs an action that sends no request without a connection", async () => {
    const h = createHarness();
    h.studio.checkingSession = false;
    const action = vi.fn();
    await render(ActionButton, {
        props: {
            action,
            requiresConnection: false,
            children: label("Open help"),
        },
        context: studioContext(h.studio),
    });

    await page.getByRole("button", { name: "Open help" }).click();

    await expect.poll(() => action.mock.calls.length).toBe(1);
    expect(h.studio.connectDialogOpen).toBe(false);
});
