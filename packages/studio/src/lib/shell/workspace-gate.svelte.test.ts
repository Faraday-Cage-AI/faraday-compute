import { afterEach, beforeEach, expect, it } from "vitest";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import {
    desktop,
    renderLayout,
    resetShell,
    signedOut,
} from "#lib/shell/testing/render-shell.ts";
import { createHarness, type Harness } from "#lib/test/studio-harness.ts";
import WorkspaceGate from "./workspace-gate.svelte";

beforeEach(async () => {
    await desktop();
});

afterEach(() => {
    resetShell();
});

function renderGate(h: Harness) {
    return render(WorkspaceGate, { context: studioContext(h.studio) });
}

/** Fails every read of the session as an unavailable server would, through every retry. */
async function exhaustRetries(h: Harness) {
    h.route = async (path) =>
        path === "/v1/session" ? h.response(503, {}) : h.normal(path);
    await h.studio.start();
    for (let retry = 0; retry < 4; retry++) await h.tick();
}

it("shows a busy loader without actions while opening or reopening", async () => {
    const h = createHarness();
    const screen = await renderGate(h);

    const opening = screen.getByRole("region", {
        name: "Opening your workspace",
    });
    await expect.element(opening).toHaveAttribute("aria-busy", "true");
    await expect
        .element(screen.getByText("Loading your saved data and runs."))
        .toHaveAttribute("role", "status");
    expect(screen.container.querySelectorAll("button")).toHaveLength(0);

    h.studio.checkingSession = false;
    h.studio.reopeningSession = true;
    const reopening = screen.getByRole("region", {
        name: "Reconnecting your workspace",
    });
    await expect.element(reopening).toHaveAttribute("aria-busy", "true");
    await expect
        .element(
            screen.getByText(
                "Checking your company sign-in. Your saved work stays here.",
            ),
        )
        .toBeVisible();
    expect(screen.container.querySelectorAll("button")).toHaveLength(0);
});

it("asks for company sign-in after a session issue and reloads to sign in", async () => {
    const h = createHarness();
    h.route = async (path) =>
        path === "/v1/session" ? h.response(403, {}) : h.normal(path);
    const screen = await renderGate(h);
    await h.studio.start();

    const gate = screen.getByRole("region", { name: "Sign in to continue" });
    await expect.element(gate).toHaveAttribute("aria-busy", "false");
    await expect
        .element(
            screen.getByText(
                "Your company identity cannot open this workspace. Check access, then sign in again.",
            ),
        )
        .toHaveAttribute("role", "status");
    const button = screen.getByRole("button", {
        name: "Continue with company sign-in",
    });
    await button.click();
    expect(h.reloads).toBe(1);
    expect(screen.container.querySelectorAll("button")).toHaveLength(1);
});

it("offers a retry and a sign-in check, without a token prompt, when the workspace stays unavailable", async () => {
    const h = createHarness();
    const screen = await renderGate(h);
    await exhaustRetries(h);

    await expect
        .element(screen.getByRole("region", { name: "Workspace unavailable" }))
        .toBeVisible();
    await expect
        .element(
            screen.getByText(
                "Could not open your workspace. Retry the connection, or reload the page to check company sign-in. No work was submitted.",
            ),
        )
        .toBeVisible();
    await expect
        .element(screen.getByRole("button", { name: "Connect to instance" }))
        .not.toBeInTheDocument();

    const checks = () =>
        h.calls.filter((call) => call.path === "/v1/session").length;
    const before = checks();
    h.route = async (path) => h.normal(path);
    await screen.getByRole("button", { name: "Retry connection" }).click();
    await expect.poll(checks).toBe(before + 1);
    await expect.poll(() => h.studio.workspace?.tenant).toBe("synthetic");
    expect(h.studio.connectDialogOpen).toBe(false);

    h.studio.disconnect(false);
    await exhaustRetries(h);
    await screen.getByRole("button", { name: "Check company sign-in" }).click();
    expect(h.reloads).toBe(1);
    expect(h.studio.connectDialogOpen).toBe(false);
});

it("offers to connect when no company session exists", async () => {
    const h = createHarness();
    signedOut(h);
    const screen = await renderGate(h);
    await h.studio.start();

    await expect
        .element(screen.getByRole("region", { name: "Open your workspace" }))
        .toHaveAttribute("aria-busy", "false");
    await expect
        .element(
            screen.getByText(
                "Connect to this instance to load your data, training runs and models.",
            ),
        )
        .toBeVisible();
    await screen.getByRole("button", { name: "Connect to instance" }).click();
    expect(h.studio.connectDialogOpen).toBe(true);
});

it("falls back to company sign-in when session storage is blocked at expiry", async () => {
    const h = createHarness();
    const screen = await renderLayout(h);
    await expect.element(screen.getByText("Page content")).toBeVisible();

    h.sessionStorage.getItem = () => {
        throw new Error("storage disabled");
    };
    const [expiry] = h.sessionTimers();
    expiry.fn();

    await expect
        .element(screen.getByRole("region", { name: "Sign in to continue" }))
        .toBeVisible();
    await expect
        .element(
            screen.getByText(
                "Your company session ended. Sign in to return to your saved work.",
            ),
        )
        .toBeVisible();
    await expect
        .element(
            screen.getByRole("button", {
                name: "Continue with company sign-in",
            }),
        )
        .toBeVisible();
    await expect
        .element(screen.getByText("Page content"))
        .not.toBeInTheDocument();
    expect(h.reloads).toBe(0);
    expect(h.storage.size).toBe(0);
});

it("shows only the recovery screen while the workspace is unavailable", async () => {
    const h = createHarness();
    h.route = async (path) =>
        path === "/v1/session" ? h.response(503, {}) : h.normal(path);
    const screen = await renderLayout(h);
    await expect
        .poll(() => h.studio.connectionIssue)
        .toContain("Checking again in 2 seconds");
    for (let retry = 0; retry < 4; retry++) await h.tick();

    await expect
        .element(screen.getByRole("region", { name: "Workspace unavailable" }))
        .toBeVisible();
    expect(screen.container.querySelectorAll("[data-count]")).toHaveLength(0);
    await expect
        .element(screen.getByRole("button", { name: "Refresh workspace" }))
        .toBeDisabled();
    await expect
        .element(screen.getByText("Page content"))
        .not.toBeInTheDocument();
    await expect
        .element(
            screen.getByRole("button", { name: "Retry connection" }).first(),
        )
        .toBeVisible();
});
