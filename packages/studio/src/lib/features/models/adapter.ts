import type { Studio } from "#lib/state/studio.svelte.ts";
import { sha256, type ManagedFileInfo } from "#lib/features/training/files.ts";
import type { TrainedModel } from "./types.ts";

export const names = [
    "adapter_config.json",
    "adapter_model.safetensors",
] as const;
export type AdapterFile = (typeof names)[number];

interface Review {
    run_id: string;
    artifact_sha256: string;
    checkpoint_sha256: string;
    checkpoint: {
        base_sha256: string;
        files: Record<AdapterFile, ManagedFileInfo>;
    };
    format: string;
    evidence_kind: string;
    permitted_use: string;
    starts_compute: boolean;
    rank: number;
    layers: number;
}

const digest = (value: unknown) =>
    typeof value === "string" && /^[a-f0-9]{64}$/.test(value);

export function canExportAdapter(model: TrainedModel) {
    return (
        model.kind === "causal-lm" &&
        model.access.allowed === true &&
        model.evaluation?.gate_passed === true &&
        model.source.evidence_kind === "synthetic" &&
        !model.serving_from &&
        /^[a-f0-9]{32}$/.test(model.id) &&
        digest(model.base_sha256) &&
        digest(model.artifact_sha256)
    );
}

export async function reviewAdapter(studio: Studio, model: TrainedModel) {
    if (!canExportAdapter(model)) throw new Error();
    const result = await studio.api<Review>(
        "/v1/managed-runs/" + model.id + "/adapter-review",
        { timeoutMs: 120000 },
    );
    if (
        result.run_id !== model.id ||
        result.artifact_sha256 !== model.artifact_sha256 ||
        result.format !== "peft-safetensors" ||
        result.evidence_kind !== "synthetic" ||
        result.permitted_use !== "copy_for_evaluation" ||
        result.starts_compute !== false ||
        !Number.isSafeInteger(result.rank) ||
        result.rank < 1 ||
        result.rank > 128 ||
        !Number.isSafeInteger(result.layers) ||
        result.layers < 1 ||
        !digest(result.checkpoint_sha256) ||
        result.checkpoint.base_sha256 !== model.base_sha256 ||
        Object.keys(result.checkpoint.files).length !== 2
    )
        throw new Error();
    // Recompute the operator's sorted JSON identity before offering commands.
    const entries = names.map((name) => {
        const { bytes, sha256: hash } = result.checkpoint.files[name];
        if (!Number.isSafeInteger(bytes) || bytes < 1 || !digest(hash))
            throw new Error();
        return [name, { bytes, sha256: hash }] as const;
    });
    const manifest = {
        base_sha256: model.base_sha256,
        files: Object.fromEntries(entries),
    };
    const size = entries[0][1].bytes + entries[1][1].bytes;
    if (
        entries[0][1].bytes > 1024 ** 2 ||
        size > 16 * 1024 ** 3 ||
        (await sha256(new Blob([JSON.stringify(manifest)]))) !==
            result.checkpoint_sha256
    )
        throw new Error();
    return { ...result, size };
}
