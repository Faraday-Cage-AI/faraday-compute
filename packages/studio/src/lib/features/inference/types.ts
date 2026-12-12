export interface InferenceEndpoint {
    [key: string]: unknown;
}

export interface InferenceRequestRecord {
    [key: string]: unknown;
}

export interface InferenceAliases {
    items: Record<string, unknown>[];
    errors: unknown[];
    next_cursor: unknown;
}

export interface InferenceMessage {
    [key: string]: unknown;
}

/** The playground, setup and alias state. Conversation text stays in this tab. */
export interface InferenceState {
    view: string;
    catalogQuery: string;
    model: string;
    messages: InferenceMessage[];
    draft: string;
    /** A chat request or stream is in flight. */
    pending: boolean;
    usagePending: boolean;
    usageError: string;
    /** Increments with each usage read, so an older read cannot overwrite a newer one. */
    readVersion: number;
    stream: boolean;
    controller: AbortController | null;
    partial: unknown;
    interrupted: unknown;
    stopRequested: boolean;
    error: string;
    requestId: string;
    sample: boolean;
    configuration: unknown;
    setupDraft: unknown;
    setupEditing: unknown;
    setupSave: unknown;
    setupRecord: unknown;
    readiness: Record<string, unknown>;
    checkingAws: string;
    accessPlan: unknown;
    aliasRecord: unknown;
    aliasDraft: unknown;
    aliasSaving: boolean;
    aliasHistory: unknown[];
}
