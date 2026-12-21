import type { Studio } from "#lib/state/studio.svelte.ts";
import type {
    CheckpointMetadata,
    ModelFilters,
    ModelInventory,
    TrainedModel,
} from "./types.ts";

/** Milliseconds between typing in the model search and reading the first page. */
export const modelSearchDelay = 250;

/** The `studio.polls` key of the session status reads on the Models page. */
export const modelSessionPoll = "models.sessions";

/** Milliseconds between session status reads, and after a failed one. */
export const modelSessionDelay = 4000;
export const modelSessionRetryDelay = 12000;

export function newModelInventory(): ModelInventory {
    return {
        awaiting: [],
        trainingError: false,
        items: [],
        errors: [],
        next_cursor: null,
        query: "",
        filters: {},
        checked_at: null,
        loaded: false,
        loading: false,
        error: "",
        request: 0,
        sessionError: false,
        watching: false,
        sessionIndex: 0,
    };
}

const namePattern = /^[a-z][a-z0-9-]{0,62}$/;
const scope = [
    "project",
    "owner",
    "lora_rank",
    "evidence_kind",
    "starting_point",
] as const;
export const isScoped = (filters: ModelFilters) =>
    !!filters.dataset_id || scope.some((k) => filters[k]);

function validMetadata(m: CheckpointMetadata) {
    return (
        typeof m?.project === "string" &&
        namePattern.test(m.project) &&
        ["mine", "member", "operator", "unknown"].includes(m.owner) &&
        ["synthetic", "customer"].includes(m.evidence_kind) &&
        ["base", "checkpoint"].includes(m.starting_point) &&
        (m.lora_rank === null ||
            (Number.isInteger(m.lora_rank) &&
                m.lora_rank >= 1 &&
                m.lora_rank <= 128))
    );
}

export function inScope(model: TrainedModel, filters: ModelFilters) {
    if (
        filters.dataset_id &&
        (model.access.allowed !== true ||
            model.serving_from ||
            model.source.kind !== "datasets" ||
            model.source.id !== filters.dataset_id)
    )
        return false;
    return scope.every(
        (key) =>
            !filters[key] ||
            (model.access.allowed === true &&
                model.metadata &&
                String(model.metadata[key]) === filters[key]),
    );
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
        (m.metadata !== undefined &&
            (m.access.allowed !== true || !validMetadata(m.metadata))) ||
        typeof m.name !== "string" ||
        typeof m.serving.available !== "boolean"
    )
        throw new Error("Model response is incomplete. Refresh to try again.");
    return m as TrainedModel;
}

interface InventoryPage {
    filters?: Omit<ModelFilters, "lora_rank"> & { lora_rank?: number };
    items: TrainedModel[];
    errors: unknown[];
    query: string;
    next_cursor: number | null;
    checked_at: unknown;
}

export function validInventoryPage(
    page: unknown,
    query: string,
    filters: ModelFilters,
): InventoryPage {
    const p = page as Partial<InventoryPage> | null;
    if (
        !p ||
        !Array.isArray(p.items) ||
        !Array.isArray(p.errors) ||
        p.query !== query ||
        // An older operator may silently ignore unfamiliar query parameters.
        Object.keys(p.filters ?? {}).length !== Object.keys(filters).length ||
        Object.entries(filters).some(([key, value]) =>
            key === "lora_rank"
                ? p.filters?.lora_rank !== Number(value)
                : p.filters?.[key as keyof ModelFilters] !== value,
        ) ||
        (p.next_cursor !== null &&
            (!Number.isInteger(p.next_cursor) || (p.next_cursor as number) < 1))
    )
        throw new Error("Incomplete inventory response");
    const items = p.items.map(validateInventoryModel);
    if (items.some((m) => !inScope(m, filters)))
        throw new Error("Checkpoint scope changed");
    return { ...p, items } as InventoryPage;
}

/** Returns true only when this page was applied to the current inventory. */
export async function refreshModelInventory(
    studio: Studio,
    append = false,
): Promise<boolean> {
    const s = studio.modelInventory;
    const epoch = studio.epoch;
    const query = s.query.trim();
    const filters = s.filters;
    const extra = new URLSearchParams(filters).toString();
    const before = append ? s.next_cursor : null;
    if (append && (!before || s.loading || s.error)) return false;
    const request = ++s.request;
    const current = () =>
        epoch === studio.epoch &&
        s === studio.modelInventory &&
        request === s.request &&
        studio.connected;
    studio.polls.stop(modelSessionPoll);
    s.loading = true;
    s.error = "";
    s.sessionError = false;
    try {
        if (filters.base_model && !namePattern.test(filters.base_model)) {
            s.error =
                "Use the registered base model name, such as qwen-4b. Use search for partial names.";
            return false;
        }
        if (filters.project && !namePattern.test(filters.project)) {
            s.error =
                "Enter an exact project name using lowercase letters, numbers and hyphens.";
            return false;
        }
        if (
            filters.lora_rank &&
            (!/^[1-9][0-9]{0,2}$/.test(filters.lora_rank) ||
                Number(filters.lora_rank) > 128)
        ) {
            s.error = "Choose a LoRA rank from 1 to 128.";
            return false;
        }
        const page = await studio.api(
            `/v1/trained-models?limit=50&query=${encodeURIComponent(query)}${extra ? `&${extra}` : ""}${before ? `&before=${before}` : ""}`,
        );
        if (!current()) return false;
        const valid = validInventoryPage(page, query, filters);
        if (before && valid.next_cursor && valid.next_cursor >= before)
            throw new Error("Invalid next page");
        const models = valid.items;
        s.items = [
            ...new Map(
                [...(append ? s.items : []), ...models].map((m) => [m.id, m]),
            ).values(),
        ];
        s.errors = append ? [...s.errors, ...valid.errors] : valid.errors;
        s.next_cursor = valid.next_cursor;
        s.checked_at = valid.checked_at;
        s.loaded = true;
        return true;
    } catch {
        if (current() && isScoped(filters)) {
            s.items = [];
            s.next_cursor = null;
            s.checked_at = null;
            s.errors = [];
        }
        if (current())
            s.error = s.items.length
                ? "Refresh failed. Showing the last saved list; open a model to check its current status."
                : "Models could not be loaded. Refresh to try again.";
        return false;
    } finally {
        if (current()) {
            s.loading = false;
            watchModelSessions(studio);
        }
    }
}

const searchTimers = new WeakMap<Studio, unknown>();

/**
 * Searches the inventory on the server for `query`. Clears the list and invalidates reads
 * in flight at once, so a late reply for an earlier query cannot replace it, then reads
 * the first page after `modelSearchDelay`.
 */
export function searchModelInventory(
    studio: Studio,
    query: string,
    filters: ModelFilters = studio.modelInventory.filters,
): void {
    const timers = studio.env.timers;
    timers.clearTimeout(searchTimers.get(studio));
    studio.polls.stop(modelSessionPoll);
    const s = studio.modelInventory;
    Object.assign(s, {
        query,
        filters: Object.fromEntries(
            Object.entries(filters).filter(([, value]) => value),
        ),
        items: [],
        errors: [],
        next_cursor: null,
        checked_at: null,
        loaded: false,
        loading: true,
        error: "",
        sessionError: false,
        request: s.request + 1,
    });
    searchTimers.set(
        studio,
        timers.setTimeout(() => {
            if (s !== studio.modelInventory) return;
            s.loading = false;
            if (studio.page === "models" && studio.connected)
                void refreshModelInventory(studio);
        }, modelSearchDelay),
    );
}

const pageHidden = () =>
    typeof document !== "undefined" && Boolean(document.hidden);

/**
 * Whether session statuses may be read now: on the Models page of a loaded workspace,
 * with the tab visible and no detail view or form open.
 */
export function canWatchModels(studio: Studio): boolean {
    return (
        studio.page === "models" &&
        Boolean(studio.workspace) &&
        studio.connected &&
        !pageHidden() &&
        !studio.detail &&
        !studio.form &&
        studio.openForms === 0
    );
}

/** Loaded models whose inference session is starting or serving. */
export function activeModelSessions(s: ModelInventory): TrainedModel[] {
    return s.items.filter(
        (m) => m.access.allowed && (m.serving.session_id || m.serving_session),
    );
}

const sameStatus = (a: TrainedModel, b: TrainedModel) =>
    JSON.stringify(a.serving) === JSON.stringify(b.serving) &&
    a.serving_session === b.serving_session &&
    a.access.allowed === b.access.allowed &&
    a.revision === b.revision;

/**
 * Rereads one active session's model at a time, in turn, and replaces its row when its
 * status changed. Keeps the search, cursor and loaded pages. Stops when no session is
 * active, the list is reloaded, or `canWatchModels` no longer holds; call it again when
 * that may have changed, such as when a dialog closes or the tab shows again.
 */
export function watchModelSessions(studio: Studio): void {
    const s = studio.modelInventory;
    const epoch = studio.epoch;
    const request = s.request;
    const current = () =>
        s === studio.modelInventory &&
        epoch === studio.epoch &&
        request === s.request &&
        !s.loading &&
        !s.error &&
        canWatchModels(studio);
    // A read in flight schedules the next one itself.
    if (s.watching && studio.polls.has(modelSessionPoll)) return;
    if (!activeModelSessions(s).length || !current()) {
        studio.polls.stop(modelSessionPoll);
        return;
    }
    studio.polls.start(modelSessionPoll, {
        scope: "page",
        delay: s.sessionError ? modelSessionRetryDelay : modelSessionDelay,
        run: async (tick) => {
            const active = activeModelSessions(s);
            if (!current() || !active.length) return null;
            const m = active[s.sessionIndex % active.length];
            s.watching = true;
            try {
                const item = validateInventoryModel(
                    await studio.api(
                        `/v1/trained-models/${encodeURIComponent(m.id)}`,
                    ),
                );
                if (!tick.active || !current()) return null;
                if (item.id !== m.id) throw new Error("Unexpected model");
                if (!inScope(item, s.filters)) {
                    s.items = s.items.filter((old) => old.id !== m.id);
                } else if (!sameStatus(item, m))
                    s.items = s.items.map((old) =>
                        old.id === m.id ? item : old,
                    );
                s.sessionError = false;
            } catch {
                if (!tick.active || !current()) return null;
                if (isScoped(s.filters)) {
                    s.items = s.items.filter((old) => old.id !== m.id);
                    s.error =
                        "Couldn’t verify checkpoint access. Refresh models to try again.";
                } else s.sessionError = true;
            } finally {
                if (tick.active) {
                    s.watching = false;
                    s.sessionIndex++;
                }
            }
            return current() && activeModelSessions(s).length
                ? s.sessionError
                    ? modelSessionRetryDelay
                    : modelSessionDelay
                : null;
        },
    });
}

/** A palette read must not change the list, its filters, or session polling. */
export async function readSearchPage(studio: Studio, before?: number) {
    const page = validInventoryPage(
        await studio.api(
            "/v1/trained-models?limit=100&query=" +
                (before ? "&before=" + before : ""),
        ),
        "",
        {},
    );
    if (before && page.next_cursor && page.next_cursor >= before)
        throw new Error("The model history did not advance.");
    return {
        items: page.items.map(validateInventoryModel),
        next: page.next_cursor,
        skipped: page.errors.length,
    };
}
