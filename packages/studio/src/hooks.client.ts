import type { ClientInit } from "@sveltejs/kit/hooks";
import { resolve } from "$app/paths";
import { legacyPageRoute } from "#lib/navigation.ts";

export const init: ClientInit = () => {
    const root = resolve("/(app)");
    if (location.pathname !== root && `${location.pathname}/` !== root) return;
    const route = legacyPageRoute(location.hash);
    if (route === null) return;
    // The router has not started yet, so $app/navigation cannot be used. Rewriting the URL
    // here makes the first navigation open the page an old `/studio/#page` link named.
    history.replaceState(history.state, "", resolve(route) + location.search);
};
