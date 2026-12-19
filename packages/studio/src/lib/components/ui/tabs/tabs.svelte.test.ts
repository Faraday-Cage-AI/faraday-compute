import { expect, it } from "vitest";
import { page, userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import TabsHarness from "#lib/test/tabs-harness.svelte";

const activeBackground = "rgb(255, 255, 255)";
const inactiveText = "rgb(96, 98, 105)";

it("shows the selected Studio tab for pointer and keyboard navigation", async () => {
    await render(TabsHarness);
    const first = page.getByRole("tab", { name: "First" });
    const second = page.getByRole("tab", { name: "Second" });

    await expect.element(first).toHaveAttribute("data-state", "active");
    expect(getComputedStyle(first.element()).backgroundColor).toBe(
        activeBackground,
    );
    expect(getComputedStyle(second.element()).color).toBe(inactiveText);

    await second.click();
    await expect.element(second).toHaveAttribute("aria-selected", "true");
    await expect.element(page.getByText("Second view")).toBeVisible();

    await expect
        .poll(() => getComputedStyle(second.element()).backgroundColor)
        .toBe(activeBackground);
    await expect
        .poll(() => getComputedStyle(first.element()).color)
        .toBe(inactiveText);

    await userEvent.keyboard("{ArrowLeft}");
    await expect.element(first).toHaveFocus();
    await expect.element(first).toHaveAttribute("aria-selected", "true");
    await expect.element(page.getByText("First view")).toBeVisible();
    await expect
        .poll(() => getComputedStyle(first.element()).backgroundColor)
        .toBe(activeBackground);
});
