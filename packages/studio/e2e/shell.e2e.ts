import { pages } from "../src/lib/navigation.ts";
import { expect, test } from "./fixtures.ts";

const url = (path: string) => `/studio${path === "/" ? "/" : path}`;

test("every page loads from the fallback page under the strict CSP", async ({
    page,
}) => {
    for (const item of pages) {
        await page.goto(url(item.path));
        await expect(page.getByRole("heading", { level: 1 })).toHaveText(
            item.label,
        );
        await expect(page).toHaveTitle("Faraday Compute");
    }
});

test("old #page links open the matching page and unknown names open Overview", async ({
    page,
}) => {
    await page.goto("/studio/#training");
    await expect(page).toHaveURL(url("/training"));
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        "Training",
    );

    await page.goto("/studio/#evals");
    await expect(page).toHaveURL(url("/evals"));
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        "Evaluations",
    );

    await page.goto("/studio/#no-such-page");
    await expect(page).toHaveURL(url("/"));
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        "Overview",
    );
});

test("navigating moves focus to the main content", async ({ page }) => {
    await page.goto(url("/"));
    await page.getByRole("link", { name: "Reviews", exact: true }).click();
    await expect(page).toHaveURL(url("/reviews"));
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Reviews");
    await expect(page.getByRole("main")).toBeFocused();

    // The route announcer reads the new title to screen readers but takes no space.
    const announcer = page.locator("#svelte-announcer");
    await expect(announcer).toHaveText("Faraday Compute");
    await expect(announcer).toHaveCSS("width", "1px");
    await expect(announcer).toHaveCSS("position", "absolute");
});
