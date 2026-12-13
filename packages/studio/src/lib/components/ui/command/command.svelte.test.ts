import { expect, it } from "vitest";
import { userEvent } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import CommandHarness from "#lib/test/command-harness.svelte";

it("filters items as the user types and shows the empty state", async () => {
    const screen = await render(CommandHarness);
    const input = screen.getByPlaceholder("Search pages");
    const option = (name: string) =>
        screen.getByRole("option", { name, exact: true });

    await expect.element(option("Deployments")).toBeVisible();
    await expect.element(option("Training")).toBeVisible();
    await expect
        .element(screen.getByText("No results found."))
        .not.toBeInTheDocument();

    await userEvent.fill(input, "dep");
    await expect.element(option("Deployments")).toBeVisible();
    await expect.element(option("Datasets")).not.toBeInTheDocument();
    await expect.element(option("Training")).not.toBeInTheDocument();

    await userEvent.fill(input, "zzz");
    await expect.element(option("Deployments")).not.toBeInTheDocument();
    await expect.element(screen.getByText("No results found.")).toBeVisible();
});
