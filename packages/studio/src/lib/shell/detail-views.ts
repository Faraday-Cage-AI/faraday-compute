import type { Component } from "svelte";
import type { Detail } from "#lib/state/types.ts";

/** What every detail view receives. */
export interface DetailViewProps {
    detail: Detail;
}

export type DetailViewLoader = () => Promise<{
    default: Component<DetailViewProps>;
}>;

/**
 * Detail view bodies by `Detail.view` name. Each loads on first use, so a page's views
 * stay out of the first download.
 */
export const detailViews: Record<string, DetailViewLoader> = {};
