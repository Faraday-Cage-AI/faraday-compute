import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import PageHeading from "#lib/components/studio/page-heading.svelte";
import BlocksSnippets from "#lib/test/blocks-snippets.svelte";

it("renders nothing without a description or actions", async () => {
    const screen = await render(PageHeading, { title: "Plans" });

    expect(screen.container.children).toHaveLength(0);
    expect(screen.container.textContent).toBe("");
});

it("shows the description without an action group", async () => {
    const screen = await render(PageHeading, {
        title: "Plans",
        description: "Plans describe a run.",
    });

    await expect
        .element(screen.getByText("Plans describe a run."))
        .toBeVisible();
    expect(screen.container.querySelector("[role=group]")).toBeNull();
});

it("labels the action group after the page title", async () => {
    await render(BlocksSnippets, { title: "Plans" });

    const group = page.getByRole("group", { name: "Plans actions" });
    await expect
        .element(group.getByRole("button", { name: "New plan" }))
        .toBeVisible();
});
