import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { createRawSnippet } from "svelte";
import { render } from "vitest-browser-svelte";
import Panel from "#lib/components/studio/panel.svelte";
import BlocksSnippets from "#lib/test/blocks-snippets.svelte";

const body = createRawSnippet(() => ({ render: () => "<p>Rows</p>" }));

it("titles the panel with a level 2 heading by default", async () => {
    const screen = await render(Panel, { title: "Plans", children: body });

    await expect
        .element(screen.getByRole("heading", { level: 2, name: "Plans" }))
        .toBeVisible();
    await expect.element(screen.getByText("Rows")).toBeVisible();
    expect(screen.container.querySelector("[data-slot=badge]")).toBeNull();
});

it("shows the count beside a level 3 title and the action in the header", async () => {
    await render(BlocksSnippets);

    const heading = page.getByRole("heading", {
        level: 3,
        name: "Recent runs",
    });
    await expect.element(heading).toBeVisible();
    expect(
        heading.element().querySelector("[data-slot=badge]")?.textContent,
    ).toBe("3");
    const header = heading.element().closest("[data-slot=card-header]");
    expect(header?.textContent).toContain("View all");
    await expect.element(page.getByText("Panel body")).toBeVisible();
});

it("shows a count of zero", async () => {
    const screen = await render(Panel, {
        title: "Plans",
        count: 0,
        children: body,
    });

    expect(
        screen.container.querySelector("[data-slot=badge]")?.textContent,
    ).toBe("0");
});
