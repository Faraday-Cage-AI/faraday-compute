import type { Studio } from "#lib/state/studio.svelte.ts";
import type { ModelInventory, TrainedModel } from "./types.ts";

export function newModelInventory(): ModelInventory {
    return {
        items: [],
        errors: [],
        next_cursor: null,
        query: "",
        checked_at: null,
        loaded: false,
        loading: false,
        error: "",
        request: 0,
    };
}

export function validateInventoryModel(model: unknown): TrainedModel {
    const m = model as Partial<TrainedModel> | null;
    if (
        !m ||
        typeof m.id !== "string" ||
        !/^[a-f0-9]{32}$/.test(m.id) ||
        !m.source ||
        !m.access ||
        !m.serving ||
        typeof m.name !== "string" ||
        typeof m.serving.available !== "boolean"
    )
        throw new Error("Model response is incomplete. Refresh to try again.");
    return m as TrainedModel;
}

interface InventoryPage {
    items: unknown[];
    errors: unknown[];
    query: string;
    next_cursor: number | null;
    checked_at: unknown;
}

function validInventoryPage(page: unknown, query: string): InventoryPage {
    const p = page as Partial<InventoryPage> | null;
    if (
        !p ||
        !Array.isArray(p.items) ||
        !Array.isArray(p.errors) ||
        p.query !== query ||
        (p.next_cursor !== null &&
            (!Number.isInteger(p.next_cursor) || (p.next_cursor as number) < 1))
    )
        throw new Error("Incomplete inventory response");
    return p as InventoryPage;
}

/** Loads the first page of trained models, or the next page when appending. */
export async function refreshModelInventory(
    studio: Studio,
    append = false,
): Promise<void> {
    const s = studio.modelInventory;
    const epoch = studio.epoch;
    const query = s.query.trim();
    const before = append ? s.next_cursor : null;
    if (append && (!before || s.loading || s.error)) return;
    const request = ++s.request;
    const current = () =>
        epoch === studio.epoch &&
        s === studio.modelInventory &&
        request === s.request &&
        studio.connected;
    s.loading = true;
    s.error = "";
    try {
        const page = await studio.api(
            `/v1/trained-models?limit=50&query=${encodeURIComponent(query)}${before ? `&before=${before}` : ""}`,
        );
        if (!current()) return;
        const valid = validInventoryPage(page, query);
        const models = valid.items.map(validateInventoryModel);
        s.items = [
            ...new Map(
                [...(append ? s.items : []), ...models].map((m) => [m.id, m]),
            ).values(),
        ];
        s.errors = append ? [...s.errors, ...valid.errors] : valid.errors;
        s.next_cursor = valid.next_cursor;
        s.checked_at = valid.checked_at;
        s.loaded = true;
    } catch {
        if (current())
            s.error = s.items.length
                ? "Refresh failed. Showing the last saved list; open a model to check its current status."
                : "Models could not be loaded. Refresh to try again.";
    } finally {
        if (current()) s.loading = false;
    }
}
