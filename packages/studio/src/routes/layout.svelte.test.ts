import { createRawSnippet } from "svelte";
import { expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import { pages } from "#lib/navigation.ts";
import { setRoute } from "#lib/test/app-state.ts";
import Layout from "./+layout.svelte";

const children = createRawSnippet(() => ({
    render: () => "<p>Page content</p>",
}));

it("links every page under /studio and marks the current one", async () => {
    setRoute("/training");
    const screen = await render(Layout, { children });

    for (const item of pages) {
        const link = screen.getByRole("link", {
            name: item.label,
            exact: true,
        });
        await expect
            .element(link)
            .toHaveAttribute(
                "href",
                `/studio${item.path === "/" ? "/" : item.path}`,
            );
    }
    await expect
        .element(screen.getByRole("link", { name: "Training", exact: true }))
        .toHaveAttribute("aria-current", "page");
    await expect
        .element(screen.getByRole("link", { name: "Overview", exact: true }))
        .not.toHaveAttribute("aria-current");
    await expect
        .element(screen.getByRole("heading", { level: 1 }))
        .toHaveTextContent("Training");
});

it("keeps the skip link, main landmark and API reference", async () => {
    setRoute("/");
    const screen = await render(Layout, { children });

    await expect
        .element(screen.getByRole("link", { name: "Skip to content" }))
        .toHaveAttribute("href", "#main");
    await expect
        .element(screen.getByRole("main"))
        .toHaveAttribute("id", "main");
    await expect
        .element(screen.getByRole("main"))
        .toHaveTextContent("Page content");
    await expect
        .element(screen.getByRole("link", { name: /API reference/ }))
        .toHaveAttribute("href", "/docs");
    await expect
        .element(screen.getByRole("link", { name: "Faraday Compute" }))
        .toHaveAttribute("href", "/studio/");
});
