export interface Environments {
    items: Record<string, unknown>[];
    errors: unknown[];
}

export interface EnvironmentReport {
    [key: string]: unknown;
}

export type EnvironmentWorker = Record<string, unknown>;

export type EnvironmentPreview = Record<string, unknown>;
