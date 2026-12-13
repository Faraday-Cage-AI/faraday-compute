import { expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import StatusBadge from "#lib/components/studio/status-badge.svelte";

const badge = (container: HTMLElement) => {
    const element = container.querySelector<HTMLElement>("[data-slot=badge]");
    if (!element) throw new Error("badge not rendered");
    return element;
};

it.each([
    ["approved", "bg-success-soft"],
    ["failed", "bg-destructive/10"],
    ["pending", "bg-warning-soft"],
    ["synthetic", "bg-info-soft"],
    ["archived", "bg-secondary"],
])("gives %s the %s tone", async (status, background) => {
    const screen = await render(StatusBadge, { status });

    expect(badge(screen.container).textContent).toBe(status);
    expect(badge(screen.container).classList).toContain(background);
});

it("shows underscores as spaces and missing statuses as Unknown", async () => {
    const screen = await render(StatusBadge, { status: "delete_failed" });
    expect(badge(screen.container).textContent).toBe("delete failed");
    expect(badge(screen.container).classList).toContain("bg-destructive/10");

    await screen.rerender({ status: null });
    expect(badge(screen.container).textContent).toBe("Unknown");
    expect(badge(screen.container).classList).toContain("bg-secondary");
});

it("uses the given tone over the status's own", async () => {
    const screen = await render(StatusBadge, {
        status: "approved",
        tone: "bad",
    });

    expect(badge(screen.container).textContent).toBe("approved");
    expect(badge(screen.container).classList).toContain("bg-destructive/10");
});
