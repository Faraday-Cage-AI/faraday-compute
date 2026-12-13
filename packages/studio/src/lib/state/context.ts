import { getContext, hasContext, setContext } from "svelte";
import { studio, type Studio } from "./studio.svelte.ts";

const key = Symbol("faraday.studio");

/** Makes `value` the Studio that this component and its children read. */
export function provideStudio(value: Studio): Studio {
    return setContext(key, value);
}

/**
 * The Studio a parent component provided, or the app's own. Call it while a component
 * initializes, like any Svelte context.
 */
export function useStudio(): Studio {
    return hasContext(key) ? getContext<Studio>(key) : studio;
}

/**
 * Mount context that gives a component under test its own Studio:
 * `render(Page, { props, context: studioContext(harness.studio) })`.
 */
export function studioContext(value: Studio): Map<symbol, Studio> {
    return new Map([[key, value]]);
}
