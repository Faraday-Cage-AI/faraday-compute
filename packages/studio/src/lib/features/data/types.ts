export interface Workspace {
    tenant: string;
    errors: unknown[];
    truncated?: boolean;
    artifacts?: Record<string, unknown>[];
    [key: string]: unknown;
}

export interface ConsoleLists {
    data: { project: string };
    environments: { tab: string; origin: string; status: string };
    evals: { tab: string };
}
