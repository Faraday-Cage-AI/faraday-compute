import { expect, it } from "vitest";
import SearchIcon from "@lucide/svelte/icons/search";
import { render } from "vitest-browser-svelte";
import StatCard from "#lib/components/studio/stat-card.svelte";

it("shows the label, value, note and icon", async () => {
    const screen = await render(StatCard, {
        label: "Snapshots",
        value: 12,
        note: "Ready to build",
        icon: SearchIcon,
    });

    const title = screen.container.querySelector("[data-slot=card-title]");
    expect(title?.textContent).toBe("12");
    expect(title?.classList).toContain("text-2xl");
    await expect.element(screen.getByText("Snapshots")).toBeVisible();
    await expect.element(screen.getByText("Ready to build")).toBeVisible();
    expect(screen.container.querySelector("svg")).not.toBeNull();
});

it("renders without a note or icon", async () => {
    const screen = await render(StatCard, { label: "Spend", value: "—" });

    expect(
        screen.container.querySelector("[data-slot=card-title]")?.textContent,
    ).toBe("—");
    expect(screen.container.querySelector("svg")).toBeNull();
    expect(
        screen.container.querySelector("[data-slot=card-content]"),
    ).toBeNull();
});
