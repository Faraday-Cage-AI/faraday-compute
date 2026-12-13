import type { Harness } from "#lib/test/studio-harness.ts";
import type {
    ArtifactManifest,
    DataArtifact,
    SnapshotPreview,
} from "../types.ts";

export const snapshotId = "5a".repeat(32);
export const datasetId = "da".repeat(32);

export function snapshot(overrides: Partial<DataArtifact> = {}): DataArtifact {
    return {
        id: snapshotId,
        kind: "snapshots",
        name: "orders",
        project: "ops",
        source_kind: "erp_jsonl",
        counts: { records: 4 },
        evidence_kind: "synthetic",
        files: { "records.jsonl": "1".repeat(64) },
        ...overrides,
    };
}

export function dataset(overrides: Partial<DataArtifact> = {}): DataArtifact {
    return {
        id: datasetId,
        kind: "datasets",
        name: "support-evals",
        project: "ops",
        metric: "exact_match",
        counts: { train: 12, dev: 4, test: 3 },
        evidence_kind: "customer",
        ...overrides,
    };
}

const policy = {
    tenant: "synthetic",
    project: "ops",
    principals: ["ops-reviewers"],
    allowed_uses: ["training", "evaluation"],
    rights_ref: "agreement-7",
    approved_by: "Ada",
};

/** The SHA-256 of `text`, as the manifest lists files. */
export async function digestOf(text: string): Promise<string> {
    const bytes = new TextEncoder().encode(text);
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    return [...new Uint8Array(digest)]
        .map((n) => n.toString(16).padStart(2, "0"))
        .join("");
}

export function datasetManifest(
    overrides: Partial<ArtifactManifest> = {},
): ArtifactManifest {
    return {
        id: datasetId,
        kind: "datasets",
        evidence_kind: "customer",
        counts: { train: 12, dev: 4, test: 3 },
        checks: { group_overlap: 0, normalized_prompt_overlap: 0 },
        split_method: "sha256(seed + NUL + group), fixed thresholds",
        spec: { name: "support-evals", metric: "exact_match" },
        sources: [{ id: snapshotId, name: "orders", policy }],
        policy: {
            tenant: "synthetic",
            project: "ops",
            principals: ["ops-reviewers"],
        },
        files: {
            "train.sft.jsonl": "2".repeat(64),
            "test.eval.jsonl": "3".repeat(64),
            "lineage.jsonl": "4".repeat(64),
        },
        source_eligibility: {
            state: "independent",
            usable: true,
            reason: "Imported independently of reviewed traces.",
        },
        ...overrides,
    };
}

export function snapshotManifest(
    overrides: Partial<ArtifactManifest> = {},
): ArtifactManifest {
    return {
        id: snapshotId,
        kind: "snapshots",
        record_count: 4,
        source: {
            name: "orders",
            kind: "erp_jsonl",
            evidence_kind: "synthetic",
            policy,
        },
        files: { "records.jsonl": "1".repeat(64) },
        source_eligibility: null,
        ...overrides,
    };
}

export function preview(
    overrides: Partial<SnapshotPreview> = {},
): SnapshotPreview {
    return {
        id: snapshotId,
        record_count: 4,
        sampled_records: 4,
        fields: [
            { path: "id", types: ["string"] },
            { path: "input", types: ["string"] },
            { path: "expected", types: ["string"] },
            { path: "entity", types: ["string"] },
        ],
        sample: [
            {
                id: "1",
                input: "Where is order 7?",
                expected: "Shipped",
                entity: "o-7",
            },
        ],
        suggestions: {
            input_field: "input",
            target_field: "expected",
            group_field: "entity",
            metric: "exact_match",
        },
        ...overrides,
    };
}

/** A response whose body is the file `text`, as artifact downloads return. */
export function fileResponse(text: string): Response {
    return {
        ok: true,
        status: 200,
        headers: { get: () => null },
        blob: async () => new Blob([text]),
    } as unknown as Response;
}

/** The JSON body of the first call to `path` with `method`. */
export function sent(h: Harness, path: string, method = "POST"): unknown {
    const call = h.calls.find(
        (c) => c.path === path && (c.options.method ?? "GET") === method,
    );
    if (!call) throw new Error(`No ${method} ${path}`);
    return JSON.parse(String(call.options.body));
}

/** Whether `path` was requested with `method`. */
export function requested(h: Harness, path: string, method = "GET"): boolean {
    return h.calls.some(
        (c) => c.path === path && (c.options.method ?? "GET") === method,
    );
}
