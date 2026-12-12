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
