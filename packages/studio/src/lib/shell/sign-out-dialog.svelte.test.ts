import { afterEach, beforeEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import {
    desktop,
    renderLayout,
    resetShell,
    signedOut,
} from "#lib/shell/testing/render-shell.ts";
import { createHarness } from "#lib/test/studio-harness.ts";

beforeEach(async () => {
    await desktop();
});

afterEach(() => {
    resetShell();
});

async function openSignOut() {
    const h = createHarness();
    const screen = await renderLayout(h);
    await expect.element(screen.getByText("Page content")).toBeVisible();
    await screen.getByRole("button", { name: "Sign out" }).click();
    const dialog = page.getByRole("alertdialog", {
        name: "Sign out of company access?",
    });
    await expect.element(dialog).toBeVisible();
    return { h, screen, dialog };
}

it("explains that signing out ends Cloudflare Access sessions, then leaves through Access logout", async () => {
    const { h, dialog } = await openSignOut();

    await expect
        .element(dialog.getByText("Signed in as operator@example.com"))
        .toBeVisible();
    await expect
        .element(
            dialog.getByText(
                "This clears the workspace from this tab and ends your Cloudflare Access sessions, including other apps protected by the same company.",
            ),
        )
        .toBeVisible();
    await dialog.getByRole("button", { name: "Sign out" }).click();

    expect(h.assigned).toEqual(["/cdn-cgi/access/logout"]);
    expect(h.studio.workspace).toBeNull();
    expect(h.studio.session).toBeNull();
    // Signing out leaves silently; the page is about to change.
    expect(h.studio.notice.visible).toBe(false);
    await expect.element(dialog).not.toBeInTheDocument();
});

it("keeps the session when the operator stays signed in", async () => {
    const { h, screen, dialog } = await openSignOut();
    await dialog.getByRole("button", { name: "Stay signed in" }).click();

    await expect.element(dialog).not.toBeInTheDocument();
    expect(h.assigned).toEqual([]);
    expect(h.studio.session?.email).toBe("operator@example.com");
    await expect.element(screen.getByText("Page content")).toBeVisible();
});

it("disconnects a token connection without asking", async () => {
    const h = createHarness();
    signedOut(h);
    const screen = await renderLayout(h);
    await h.studio.connectWithToken("a".repeat(64));

    await expect
        .element(screen.getByText("Connected", { exact: true }))
        .toBeVisible();
    await screen.getByRole("button", { name: "Disconnect" }).click();

    await expect
        .element(
            screen.getByRole("status").filter({
                hasText: "Disconnected. Token and loaded records cleared.",
            }),
        )
        .toBeVisible();
    expect(h.studio.token).toBe("");
    expect(h.assigned).toEqual([]);
    await expect
        .element(screen.getByRole("region", { name: "Open your workspace" }))
        .toBeVisible();
    await expect.element(page.getByRole("alertdialog")).not.toBeInTheDocument();
});

it("asks for a token from the sidebar when not connected", async () => {
    const h = createHarness();
    signedOut(h);
    const screen = await renderLayout(h);
    await screen.getByRole("button", { name: "Connect", exact: true }).click();

    await expect
        .element(page.getByRole("dialog", { name: "Connect to this instance" }))
        .toBeVisible();
});
