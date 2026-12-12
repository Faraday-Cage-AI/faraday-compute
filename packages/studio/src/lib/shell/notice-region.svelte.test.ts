import { afterEach, expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { resetShell } from "#lib/shell/testing/render-shell.ts";
import { createHarness } from "#lib/test/studio-harness.ts";
import NoticeRegion from "./notice-region.svelte";

afterEach(() => {
    resetShell();
});

it("announces notices in one status region", async () => {
    const h = createHarness();
    const screen = await render(NoticeRegion, {
        context: studioContext(h.studio),
    });
    const region = screen.getByRole("status");

    await expect.element(region).toBeInTheDocument();
    await expect.element(region).toHaveTextContent("");
    h.studio.notify("Workspace refreshed.");
    await expect.element(region).toHaveTextContent("Workspace refreshed.");
    expect(region.element().querySelector('[role="alert"]')).toBeNull();
    expect(
        region.element().querySelector('[data-slot="alert"]')?.className,
    ).not.toContain("text-destructive");

    const [, timer] = [...h.timers].at(-1)!;
    expect(timer.delay).toBe(6500);
    timer.fn();
    await expect.element(region).toHaveTextContent("");
    await expect.element(region).toBeInTheDocument();
});

it("shows errors with the destructive look", async () => {
    const h = createHarness();
    const screen = await render(NoticeRegion, {
        context: studioContext(h.studio),
    });
    h.studio.notify("Trace refresh failed. Try refreshing again.", true);

    const region = screen.getByRole("status");
    await expect
        .element(region)
        .toHaveTextContent("Trace refresh failed. Try refreshing again.");
    const alert = region.element().querySelector('[data-slot="alert"]');
    expect(alert?.getAttribute("data-error")).toBe("true");
    expect(alert?.className).toContain("text-destructive");
    expect(alert?.getAttribute("role")).toBeNull();
});
