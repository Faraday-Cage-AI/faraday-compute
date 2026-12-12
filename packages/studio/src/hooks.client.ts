import type { ClientInit } from "@sveltejs/kit/hooks";
import { resolve } from "$app/paths";
import { legacyPagePath } from "#lib/navigation.ts";

export const init: ClientInit = () => {
    const root = resolve("/");
    if (location.pathname !== root && `${location.pathname}/` !== root) return;
    const path = legacyPagePath(location.hash);
    if (path === null) return;
    // The router has not started yet, so $app/navigation cannot be used. Rewriting the URL
    // here makes the first navigation open the page an old `/studio/#page` link named.
    history.replaceState(history.state, "", resolve(path) + location.search);
};
