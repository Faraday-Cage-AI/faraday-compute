import { pages } from "../src/lib/navigation.ts";
import {
    connect,
    expectSignedOutGate,
    isPhone,
    navigation,
    url,
} from "./helpers.ts";
import { expect, test } from "./fixtures.ts";

test("every page loads from the fallback page under the strict CSP and waits for a workspace", async ({
    page,
}) => {
    for (const item of pages) {
        await page.goto(url(item.path));
        await expect(page.getByRole("heading", { level: 1 })).toHaveText(
            item.label,
        );
        await expect(page).toHaveTitle("Faraday Compute");
        await expectSignedOutGate(page);
        await expect(page.getByText("No data loaded")).toBeVisible();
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
    const nav = await navigation(page);
    await nav.getByRole("link", { name: "Reviews", exact: true }).click();
    await expect(page).toHaveURL(url("/reviews"));
    await expect(page.getByRole("heading", { level: 1 })).toHaveText("Reviews");
    await expect(page.getByRole("main")).toBeFocused();
    if (isPhone(page)) {
        await expect(
            page.getByRole("dialog", { name: "Navigation" }),
        ).toBeHidden();
        await expect(
            page.getByRole("button", { name: "Toggle navigation" }),
        ).toHaveAttribute("aria-expanded", "false");
    }
    await expect(
        (await navigation(page)).getByRole("link", {
            name: "Reviews",
            exact: true,
        }),
    ).toHaveAttribute("aria-current", "page");

    // The route announcer reads the new title to screen readers but takes no space.
    const announcer = page.locator("#svelte-announcer");
    await expect(announcer).toHaveText("Faraday Compute");
    await expect(announcer).toHaveCSS("width", "1px");
    await expect(announcer).toHaveCSS("position", "absolute");
});

test("the collapsed sidebar survives a reload and is the only stored value", async ({
    page,
}) => {
    test.skip(isPhone(page), "Phones show the navigation as a sheet.");
    await page.goto(url("/"));
    const collapse = page.getByRole("button", { name: "Collapse sidebar" });
    await expect(collapse).toHaveAttribute("aria-expanded", "true");
    const wordmark = page
        .getByRole("link", { name: "Faraday Compute", exact: true })
        .locator(":scope > span");
    await expect(wordmark).toBeVisible();
    expect(
        await wordmark.evaluate(async (label) => {
            await document.fonts.ready;
            return label.scrollWidth <= label.clientWidth;
        }),
    ).toBe(true);
    await collapse.click();
    const expand = page.getByRole("button", { name: "Expand sidebar" });
    await expect(expand).toHaveAttribute("aria-expanded", "false");

    await page.reload();
    await expect(expand).toBeVisible();
    await expect(
        page.locator('[data-slot="sidebar"][data-state="collapsed"]'),
    ).toBeVisible();
    // Icons keep their page names.
    await expect(
        page.getByRole("link", { name: "Training", exact: true }),
    ).toBeVisible();
    expect(await page.evaluate(() => Object.keys(localStorage))).toEqual([
        "faraday.sidebar.compact",
    ]);

    await expand.click();
    await expect(
        page.getByRole("button", { name: "Collapse sidebar" }),
    ).toBeVisible();
    // Section labels fade back in; the accessibility check runs once they are opaque.
    await expect(
        page.locator('[data-sidebar="group-label"]').first(),
    ).toHaveCSS("opacity", "1");
});

test("on phones the header opens the navigation and Escape closes it", async ({
    page,
}) => {
    test.skip(!isPhone(page), "Desktop shows the sidebar inline.");
    await page.goto(url("/training"));
    const toggle = page.getByRole("button", { name: "Toggle navigation" });
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(
        page.getByRole("link", { name: "Overview", exact: true }),
    ).toBeHidden();

    await toggle.click();
    const sheet = page.getByRole("dialog", { name: "Navigation" });
    await expect(sheet).toBeVisible();
    await expect(toggle).toHaveAttribute("aria-expanded", "true");
    await expect(
        sheet.getByRole("link", { name: "Training", exact: true }),
    ).toHaveAttribute("aria-current", "page");
    await expect(
        sheet.getByRole("button", { name: "Connect", exact: true }),
    ).toBeVisible();

    await page.keyboard.press("Escape");
    await expect(sheet).toBeHidden();
    await expect(toggle).toHaveAttribute("aria-expanded", "false");
    await expect(toggle).toBeFocused();
});

test("each connected page has one visible title and keeps its workspace navigation", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    for (const item of pages) {
        if (item.id !== "overview") {
            const nav = await navigation(page);
            await nav
                .getByRole("navigation")
                .getByRole("link", { name: item.label, exact: true })
                .click();
            await expect(page).toHaveURL(url(item.path));
        }
        const heading = page.getByRole("heading", { level: 1 });
        await expect(heading).toHaveCount(1);
        await expect(heading).toHaveText(item.label);
        await expect(heading).toBeVisible();
        await expect(
            page.getByRole("button", { name: "Search workspace" }),
        ).toBeVisible();
    }
});

test("a failed page download offers a fresh load of the same screen", async ({
    page,
}) => {
    await page.goto(url("/developer"));
    await expectSignedOutGate(page);
    const nav = await navigation(page);
    const chunks = "**/studio/_app/immutable/nodes/*.js";
    await page.route(chunks, (route) => route.abort("failed"));
    await nav.getByRole("link", { name: "Deployment", exact: true }).click();
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        "Couldn’t open Deployment",
    );
    await expect(page.getByText("Internal Error")).toHaveCount(0);

    await page.unroute(chunks);
    await page.getByRole("button", { name: "Try again" }).click();
    await expect(page).toHaveURL(url("/deployment"));
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        "Deployment",
    );
    await expectSignedOutGate(page);
});

test("an unknown link never echoes the URL or a private identifier", async ({
    page,
}) => {
    const id = "managed-0b3c642ef8214edefcc4725ccdf7aad1";
    await page.goto(url(`/old/${id}`));
    await expect(page.getByRole("heading", { level: 1 })).toHaveText(
        "Page not found",
    );
    await expect(page.locator("body")).not.toContainText(id);
    await page.getByRole("link", { name: "Back to overview" }).click();
    await expect(page).toHaveURL(url("/"));
    await expectSignedOutGate(page);
});

test("workspace search switches to MCP and back with focus and selection intact", async ({
    page,
}) => {
    await page.goto(url("/"));
    await connect(page);
    await page.getByRole("button", { name: "Search workspace" }).click();
    const dialog = page.getByRole("dialog", { name: "Search workspace" });
    const input = dialog.getByRole("combobox");
    await expect(input).toBeFocused();
    expect(
        await dialog.evaluate(async (panel) => {
            await document.fonts.ready;
            return Array.from(document.fonts).some(
                (font) =>
                    font.status === "loaded" &&
                    font.family.includes("Inter Variable") &&
                    getComputedStyle(panel).fontFamily.includes(
                        "Inter Variable",
                    ),
            );
        }),
    ).toBe(true);
    await expect(
        dialog.getByRole("option", { name: "Training", exact: true }),
    ).toBeVisible();
    await dialog.getByRole("button", { name: "MCP tasks" }).click();
    await expect(input).toBeFocused();
    await expect(
        dialog.getByRole("option", { name: "Preview training" }),
    ).toBeVisible();
    await expect(
        dialog.getByRole("option", { name: "Review budgets" }),
    ).toBeVisible();
    await dialog.getByRole("button", { name: "All results" }).click();
    await expect(input).toHaveValue("");
    await input.fill("no matching record");
    await expect(dialog.getByText("No matching records.")).toBeVisible();
    await dialog.getByRole("button", { name: "Clear search" }).click();
    await expect(input).toBeFocused();
    await input.pressSequentially("evals");
    // A saved dataset such as order-evals can also match. Pages come first.
    await expect(dialog.getByRole("option").first()).toHaveAccessibleName(
        "Evaluations",
    );
    await input.press("Enter");
    await expect(page).toHaveURL(url("/evals"));
    await expect(page.getByRole("main")).toBeFocused();
    const tabs = page
        .getByRole("tablist", { name: "Evaluation views" })
        .getByRole("tab");
    await expect(tabs).toHaveCount(4);
    // A visible sidebar can leave the tabs less space on a tablet than on a phone.
    const widths = isPhone(page) ? [390, 320] : [1440, 1024, 768];
    for (const width of widths) {
        await page.setViewportSize({ width, height: 844 });
        await expect
            .poll(() =>
                tabs.evaluateAll(
                    (items) =>
                        new Set(items.map((x) => x.getBoundingClientRect().top))
                            .size,
                ),
            )
            .toBe(1);
    }
});
