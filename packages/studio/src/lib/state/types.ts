import type { FetchFunction } from "#lib/api/fetch.ts";
import type { StudioPage } from "#lib/navigation.ts";
import type { Timers } from "#lib/polling/registry.ts";

export type PageId = StudioPage["id"];

/** What Studio needs from the browser, replaceable in tests. */
export interface StudioEnvironment {
    fetch: FetchFunction;
    reload(): void;
    assign(url: string): void;
    online(): boolean;
    timers: Timers;
}

/** The record shown in the detail view. */
export interface Detail {
    /** Identity of the open record, such as "plan:<id>". Late reads compare it before writing. */
    key: string;
    title: string;
    /** The small heading above the title, such as the record type. */
    label: string;
    /** The entry in `#lib/shell/detail-views.ts` that renders the body. */
    view: string;
    /** What that view needs to find its record, such as `{ id }`. */
    params?: Record<string, string>;
}

export interface Notice {
    message: string;
    error: boolean;
    visible: boolean;
}

/** The record a page or detail view acts on, such as `{ type: "managed-run", id }`. */
export type Selected = {
    type: string;
    id?: string;
    [key: string]: unknown;
} | null;
