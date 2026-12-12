import { afterEach, expect, it, vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import FilterInput from "#lib/components/studio/filter-input.svelte";
import { studioContext } from "#lib/state/context.ts";
import { createHarness } from "#lib/test/studio-harness.ts";

afterEach(() => {
    vi.unstubAllGlobals();
});

it("shows and updates the Studio filter", async () => {
    const h = createHarness();
    h.studio.filter = "plan";
    await render(FilterInput, {
        props: { placeholder: "Filter plans" },
        context: studioContext(h.studio),
    });
    const input = page.getByRole("searchbox", { name: "Filter plans" });

    await expect.element(input).toHaveValue("plan");
    await expect.element(input).toHaveAttribute("placeholder", "Filter plans");

    await input.fill("run-7");
    expect(h.studio.filter).toBe("run-7");

    h.studio.filter = "";
    await expect.element(input).toHaveValue("");
});

it("gives each filter its own id", async () => {
    const h = createHarness();
    const context = studioContext(h.studio);
    const first = await render(FilterInput, {
        props: { placeholder: "Filter plans" },
        context,
    });
    const second = await render(FilterInput, {
        props: { placeholder: "Filter runs" },
        context,
    });

    const a = first.container.querySelector("input");
    const b = second.container.querySelector("input");
    expect(a?.id).toBeTruthy();
    expect(a?.id).not.toBe(b?.id);
});
