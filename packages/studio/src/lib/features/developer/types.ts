export type ApiSchemas = Record<string, unknown>;

export type ApiPaths = Record<string, unknown>;

export type ApiExample = Record<string, unknown>;

export type ProviderConfiguration = Record<string, unknown>;

export type ProviderDraft = Record<string, unknown>;

export interface OpenApiDocument {
    components: { schemas: ApiSchemas };
    paths: ApiPaths;
    [key: string]: unknown;
}

/** One documented endpoint from `GET /v1/providers`. */
export type ProviderPreset = {
    id: string;
    name: string;
    note: string;
    api_key_env: string | null;
    workflow_protocol?: string | null;
    [key: string]: unknown;
};

/** The response of `GET /v1/providers`. */
export type ProviderCatalog = {
    providers: ProviderPreset[];
    [key: string]: unknown;
};

/** One target of a validated comparison configuration. */
export type ComparisonTarget = {
    name: string;
    provider?: string;
    model: string;
    model_revision: string;
    base_url: string;
    api_key_env: string;
    [key: string]: unknown;
};

/** The response of `POST /v1/providers/configuration`, saved as `targets.json`. */
export type ComparisonConfiguration = {
    source_target: string;
    targets: ComparisonTarget[];
    [key: string]: unknown;
};
