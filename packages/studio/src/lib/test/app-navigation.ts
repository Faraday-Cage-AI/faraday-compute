// Components under test register navigation callbacks; nothing navigates in a component test.
// `goto` records where it was asked to go, and `navigated` runs the afterNavigate callbacks
// of mounted components, as a client-side navigation would.
import { onDestroy } from "svelte";
import { page } from "./app-state.ts";

interface Navigation {
    from: { url: URL; route: { id: string | null } } | null;
    to: { url: URL; route: { id: string | null } } | null;
    type: string;
}

type AfterNavigate = (navigation: Navigation) => void;

const afterCallbacks = new Set<AfterNavigate>();

/** URLs passed to `goto`, oldest first. Tests clear it with `gotoCalls.length = 0`. */
export const gotoCalls: string[] = [];

export function afterNavigate(callback: AfterNavigate) {
    afterCallbacks.add(callback);
    onDestroy(() => afterCallbacks.delete(callback));
}
export function replaceState(url: string | URL, state: object) {
    page.url = new URL(url, page.url);
    page.state = state;
}
export function beforeNavigate() {}
export function onNavigate() {}
export async function goto(url: string | URL) {
    gotoCalls.push(String(url));
}

/** Runs every mounted afterNavigate callback for a link navigation to the current route. */
export function navigated(from: URL = new URL("/studio/", page.url)) {
    const navigation: Navigation = {
        from: { url: from, route: { id: null } },
        to: { url: page.url, route: { id: page.route.id } },
        type: "link",
    };
    for (const callback of afterCallbacks) callback(navigation);
}
