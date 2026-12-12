import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import RawDetails from "#lib/components/studio/raw-details.svelte";

it("shows the JSON only after expanding, escaping markup", async () => {
    const value = { id: "plan-1", note: "<script>alert(1)</script>" };
    const screen = await render(RawDetails, { value });
    const trigger = page.getByRole("button", { name: "Raw JSON" });

    await expect.element(trigger).toHaveAttribute("aria-expanded", "false");
    const closed = screen.container.querySelector("pre");
    expect(closed === null || !closed.checkVisibility()).toBe(true);

    await trigger.click();
    await expect.element(trigger).toHaveAttribute("aria-expanded", "true");
    const pre = screen.container.querySelector("pre");
    expect(pre?.checkVisibility()).toBe(true);
    expect(pre?.textContent).toBe(JSON.stringify(value, null, 2));
    expect(screen.container.querySelector("script")).toBeNull();
});

it("takes a custom title", async () => {
    await render(RawDetails, { value: [1], title: "Complete report" });

    await expect
        .element(page.getByRole("button", { name: "Complete report" }))
        .toBeVisible();
});
