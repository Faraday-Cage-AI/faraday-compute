import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import TabsHarness from "#lib/test/tabs-harness.svelte";

const white = "rgb(255, 255, 255)";
// --muted-foreground, which keeps unselected tabs at WCAG AA contrast on --muted.
const muted = "rgb(102, 112, 133)";

it("styles the selected tab from bits-ui's data-state attribute", async () => {
    await render(TabsHarness);
    const first = page.getByRole("tab", { name: "First" });
    const second = page.getByRole("tab", { name: "Second" });

    await expect.element(first).toHaveAttribute("data-state", "active");
    expect(getComputedStyle(first.element()).backgroundColor).toBe(white);
    expect(getComputedStyle(second.element()).color).toBe(muted);

    await second.click();

    await expect
        .poll(() => getComputedStyle(second.element()).backgroundColor)
        .toBe(white);
    await expect
        .poll(() => getComputedStyle(first.element()).color)
        .toBe(muted);
});
