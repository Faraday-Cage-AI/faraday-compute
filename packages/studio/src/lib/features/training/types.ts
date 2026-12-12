export interface Plan {
    [key: string]: unknown;
}

export interface TrainingDrafts {
    items: Record<string, unknown>[];
    errors: unknown[];
    truncated: boolean;
}

export interface ManagedCatalog {
    models: unknown[];
    available?: boolean;
    [key: string]: unknown;
}

export interface ManagedRun {
    id: string;
    [key: string]: unknown;
}

export interface ManagedState {
    catalog: ManagedCatalog | null;
    items: ManagedRun[];
    tab: "runs" | "recorded" | "drafts";
    filter: "all" | "active" | "inactive";
    model: string;
    checkedAt: number | null;
    /** A submission whose response was interrupted, kept so it can be checked or retried. */
    pending: unknown;
    error: string;
}

export interface TrainingRecords {
    items: Record<string, unknown>[];
    errors: unknown[];
    next_cursor: unknown;
    error: string;
}
