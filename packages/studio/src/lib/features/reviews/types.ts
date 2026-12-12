/** The review a correction received. */
export interface CorrectionReview {
    reviewer?: string;
    decision?: string;
    note?: string;
    at?: string;
    [key: string]: unknown;
}

/** What a person recorded in a correction. */
export interface CorrectionContent {
    workflow?: string;
    lesson_key?: string;
    scope?: Record<string, string>;
    input?: string;
    original_output?: string;
    corrected_output?: string;
    lesson?: string;
    reason?: string;
    source_ref?: string;
    submitted_by?: string;
    [key: string]: unknown;
}

export interface Correction {
    id?: string;
    /** "pending", "approved" or "rejected". */
    status?: string;
    created_at?: string;
    digest?: string;
    content?: CorrectionContent;
    review?: CorrectionReview | null;
    [key: string]: unknown;
}

/** One reviewed lesson of a lesson set version. */
export interface CapabilityLesson {
    correction_id?: string;
    key?: string;
    scope?: Record<string, string>;
    lesson?: string;
    reason?: string;
    source_ref?: string;
    review?: CorrectionReview | null;
    [key: string]: unknown;
}

export interface CapabilityContent {
    name?: string;
    workflow?: string;
    version?: number;
    created_at?: string;
    lessons?: CapabilityLesson[];
    [key: string]: unknown;
}

/** A lesson set version. */
export interface Capability {
    id?: string;
    /** "draft", "active" or "retired". */
    status?: string;
    digest?: string;
    content?: CapabilityContent;
    [key: string]: unknown;
}
