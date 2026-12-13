import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import EmptyState from "#lib/components/studio/empty-state.svelte";
import BlocksSnippets from "#lib/test/blocks-snippets.svelte";

it("shows the icon, title, description and action", async () => {
    await render(BlocksSnippets);

    const empty = page.getByRole("heading", { name: "No models yet" });
    await expect.element(empty).toBeVisible();
    const root = empty.element().closest("[data-slot=empty]");
    expect(root?.querySelector("[data-slot=empty-icon] svg")).not.toBeNull();
    expect(root?.textContent).toContain("Train a model to see it here.");
    await expect
        .element(page.getByRole("button", { name: "Start training" }))
        .toBeVisible();
});

it("renders only the title when nothing else is given", async () => {
    const screen = await render(EmptyState, { title: "Nothing here" });

    await expect
        .element(screen.getByRole("heading", { name: "Nothing here" }))
        .toBeVisible();
    expect(screen.container.querySelector("[data-slot=empty-icon]")).toBeNull();
    expect(
        screen.container.querySelector("[data-slot=empty-description]"),
    ).toBeNull();
    expect(
        screen.container.querySelector("[data-slot=empty-content]"),
    ).toBeNull();
});
