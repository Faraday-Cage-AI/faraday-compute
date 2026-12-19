import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import SidebarHarness from "#lib/test/sidebar-harness.svelte";

const key = "faraday.sidebar.compact";

beforeEach(async () => {
    // The sidebar only stores its state on desktop; narrower viewports use the sheet.
    await page.viewport(1280, 800);
    localStorage.clear();
});

afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
});

function sidebar(container: HTMLElement) {
    const element = container.querySelector('[data-slot="sidebar"]');
    if (!element) throw new Error("sidebar not rendered");
    return element;
}

it("remembers the collapsed state in local storage, not cookies", async () => {
    const screen = await render(SidebarHarness);
    const trigger = screen.getByRole("button", { name: "Toggle Sidebar" });

    expect(sidebar(screen.container).getAttribute("data-state")).toBe(
        "expanded",
    );
    await trigger.click();
    await expect
        .poll(() => sidebar(screen.container).getAttribute("data-state"))
        .toBe("collapsed");
    expect(localStorage.getItem(key)).toBe("true");

    await trigger.click();
    await expect
        .poll(() => sidebar(screen.container).getAttribute("data-state"))
        .toBe("expanded");
    expect(localStorage.getItem(key)).toBe("false");
    expect(document.cookie).toBe("");
});

it("starts collapsed when the operator left it collapsed", async () => {
    localStorage.setItem(key, "true");
    const screen = await render(SidebarHarness);

    expect(sidebar(screen.container).getAttribute("data-state")).toBe(
        "collapsed",
    );
});

it("still toggles when local storage throws", async () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
        throw new Error("storage disabled");
    });
    const setItem = vi
        .spyOn(Storage.prototype, "setItem")
        .mockImplementation(() => {
            throw new Error("storage disabled");
        });
    const screen = await render(SidebarHarness);
    const trigger = screen.getByRole("button", { name: "Toggle Sidebar" });

    expect(sidebar(screen.container).getAttribute("data-state")).toBe(
        "expanded",
    );
    await trigger.click();
    await expect
        .poll(() => sidebar(screen.container).getAttribute("data-state"))
        .toBe("collapsed");
    await trigger.click();
    await expect
        .poll(() => sidebar(screen.container).getAttribute("data-state"))
        .toBe("expanded");
    expect(setItem).toHaveBeenCalledTimes(2);
});

it("takes the sidebar widths from layout.css", async () => {
    const screen = await render(SidebarHarness);
    const wrapper = screen.container.querySelector<HTMLElement>(
        '[data-slot="sidebar-wrapper"]',
    );
    const container = screen.container.querySelector<HTMLElement>(
        '[data-slot="sidebar-container"]',
    );
    if (!wrapper || !container) throw new Error("sidebar not rendered");
    const style = getComputedStyle(wrapper);
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);

    expect(style.getPropertyValue("--sidebar-width").trim()).toBe("15.5rem");
    expect(style.getPropertyValue("--sidebar-width-icon").trim()).toBe(
        "3.5rem",
    );
    expect(container.getBoundingClientRect().width).toBe(15.5 * rem);
});
