export interface TrainedModel {
    id: string;
    name: string;
    source: Record<string, unknown>;
    access: Record<string, unknown>;
    serving: { available: boolean; [key: string]: unknown };
    [key: string]: unknown;
}

export interface ModelInventory {
    items: TrainedModel[];
    errors: unknown[];
    next_cursor: number | null;
    query: string;
    checked_at: unknown;
    loaded: boolean;
    loading: boolean;
    error: string;
    /** Increments with each read, so only the latest read applies. */
    request: number;
}
