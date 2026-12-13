/** What a saved compute setup configures. The server adds the tenant and cluster context. */
export interface ClusterProfileContent {
    tenant?: string;
    context: string;
    name: string;
    storage_class: string;
    training_image?: string | null;
    evaluation_image?: string | null;
    serving_image?: string | null;
    weights_gib?: number;
    dataset_gib?: number;
    output_gib?: number;
    [key: string]: unknown;
}

/** A saved compute setup, as `GET /v1/cluster/profiles` lists it. */
export interface ClusterProfile {
    id: string;
    created_at?: string;
    content: ClusterProfileContent;
    qualification?: string;
    [key: string]: unknown;
}

/** One result of `GET /v1/cluster/check`. */
export interface ClusterCheckItem {
    name: string;
    status: string;
    detail?: string;
    [key: string]: unknown;
}

/** `GET /v1/cluster/check`: read-only cluster diagnostics. */
export interface ClusterCheck {
    checks: ClusterCheckItem[];
    [key: string]: unknown;
}
