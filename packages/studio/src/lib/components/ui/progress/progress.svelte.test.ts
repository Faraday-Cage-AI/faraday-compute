import { expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import { Progress } from "#lib/components/ui/progress/index.js";

it("moves the indicator with the value", async () => {
    const screen = await render(Progress, { value: 25, max: 100 });
    const indicator = screen.container.querySelector<HTMLElement>(
        '[data-slot="progress-indicator"]',
    );
    if (!indicator) throw new Error("indicator not rendered");

    expect(indicator.getAttribute("style")).toBe(
        "transform: translateX(-75%);",
    );

    await screen.rerender({ value: 60, max: 100 });
    await expect.poll(() => indicator.style.transform).toBe("translateX(-40%)");
});
