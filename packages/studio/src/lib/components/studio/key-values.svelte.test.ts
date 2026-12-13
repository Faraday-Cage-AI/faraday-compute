import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import KeyValues from "#lib/components/studio/key-values.svelte";
import BlocksSnippets from "#lib/test/blocks-snippets.svelte";

function pairs(container: HTMLElement): [string, string][] {
    const terms = [...container.querySelectorAll("dt")];
    return terms.map((dt) => [
        dt.textContent ?? "",
        dt.nextElementSibling?.textContent?.trim() ?? "",
    ]);
}

it("lists entries and shows a dash for empty values", async () => {
    const screen = await render(KeyValues, {
        entries: [
            ["Owner", "ops"],
            ["Steps", 0],
            ["Region", ""],
            ["Started", null],
            ["Ended", undefined],
        ],
    });

    expect(screen.container.querySelector("dl")).not.toBeNull();
    expect(pairs(screen.container)).toEqual([
        ["Owner", "ops"],
        ["Steps", "0"],
        ["Region", "—"],
        ["Started", "—"],
        ["Ended", "—"],
    ]);
});

it("renders custom items after the entries", async () => {
    const screen = await render(BlocksSnippets);

    expect(pairs(screen.container)).toEqual([
        ["Owner", "ops"],
        ["Status", "approved"],
        ["Link", "Runs"],
    ]);
    await expect
        .element(page.getByRole("link", { name: "Runs" }))
        .toHaveAttribute("href", "#runs");
});

it("renders markup in values as text", async () => {
    const markup = "<b>bold</b>";
    const screen = await render(KeyValues, { entries: [[markup, markup]] });

    expect(screen.container.querySelector("b")).toBeNull();
    expect(pairs(screen.container)).toEqual([[markup, markup]]);
});
