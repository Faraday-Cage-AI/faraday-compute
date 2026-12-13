import { createRawSnippet } from "svelte";
import { vi } from "vitest";
import { page } from "vitest/browser";
import { render } from "vitest-browser-svelte";
import { studioContext } from "#lib/state/context.ts";
import { gotoCalls } from "#lib/test/app-navigation.ts";
import { setRoute } from "#lib/test/app-state.ts";
import type { Harness } from "#lib/test/studio-harness.ts";
import Layout from "../../../routes/(app)/+layout.svelte";

export const pageContent = createRawSnippet(() => ({
    render: () => "<p>Page content</p>",
}));

/** Renders the Studio layout around a placeholder page, reading `h.studio`. */
export function renderLayout(h: Harness, route = "/") {
    setRoute(route);
    return render(Layout, {
        props: { children: pageContent },
        context: studioContext(h.studio),
    });
}

/** Answers the session check as a token-only instance does, so Studio waits for a token. */
export function signedOut(h: Harness) {
    h.route = async (path) =>
        path === "/v1/session"
            ? h.response(401, { detail: "Not authenticated" })
            : h.normal(path);
}

/** The sidebar renders inline from 768 px; narrower viewports use a sheet. */
export function desktop() {
    return page.viewport(1280, 800);
}

export function phone() {
    return page.viewport(414, 896);
}

export function resetShell() {
    vi.unstubAllGlobals();
    gotoCalls.length = 0;
}
