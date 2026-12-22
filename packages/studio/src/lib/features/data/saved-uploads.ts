import type { ManagedCatalog } from "#lib/features/training/types.ts";
import type { ArtifactManifest, DataArtifact, Workspace } from "./types.ts";

// Per Datta, Dec 21, 2026 product review. Connecting an operator later
// must preserve the existing project and permission boundary.
export function validProject(name: string) {
    return /^[a-z][a-z0-9-]{0,62}$/.test(name);
}

const digest = /^[a-f0-9]{64}$/;
type SavedData = DataArtifact & {
    name: string;
    project: string;
    files: Record<string, string>;
    evidence_kind: "customer" | "synthetic";
};

export function savedUploads(workspace: Workspace | null): SavedData[] {
    return (workspace?.artifacts ?? []).filter((item): item is SavedData => {
        const d = item as Partial<DataArtifact>;
        return (
            d.kind === "datasets" &&
            d.reviewed_upload === true &&
            typeof d.project === "string" &&
            validProject(d.project) &&
            typeof d.name === "string" &&
            typeof d.id === "string" &&
            digest.test(d.id) &&
            (d.evidence_kind === "customer" ||
                d.evidence_kind === "synthetic") &&
            (d.metric === "exact_match" || d.metric === "json_match") &&
            digest.test(d.files?.["train.sft.jsonl"] ?? "") &&
            digest.test(d.files?.["dev.eval.jsonl"] ?? "") &&
            digest.test(d.files?.["test.eval.jsonl"] ?? "")
        );
    });
}

export function savedIssue(
    d: SavedData,
    catalog: ManagedCatalog,
    workspace: Workspace,
) {
    if (catalog.project !== d.project)
        return "This dataset belongs to another project. Connect compute for its original project.";
    const customer = d.evidence_kind === "customer";
    if (
        customer &&
        (catalog.customer_uploads !== true ||
            catalog.synthetic_only ||
            workspace.synthetic_only)
    )
        return "This connection does not allow company data.";
    const pairs = !!d.files["train.dpo.jsonl"];
    if (pairs && customer && catalog.customer_sft_only)
        return "This connection only accepts company examples without preference pairs.";
    const allowed = pairs ? ["dpo", "reward"] : ["sft"];
    if (
        !catalog.training_options?.some(
            (o) => allowed.includes(o.method) && o.models.length,
        )
    )
        return "No approved model supports these examples on this connection.";
    return "";
}

export function verifySavedUpload(
    d: SavedData,
    manifest: ArtifactManifest,
    tenant: string,
) {
    const sources = manifest.sources;
    const policy = sources?.[0]?.policy;
    if (manifest.source_eligibility?.usable !== true)
        throw new Error(
            "Review source permissions in Data before using these examples.",
        );
    if (
        manifest.id !== d.id ||
        manifest.kind !== "datasets" ||
        !manifest.reviewed_upload ||
        manifest.trace_source ||
        sources?.length !== 1 ||
        manifest.evidence_kind !== d.evidence_kind ||
        manifest.spec?.name !== d.name ||
        manifest.spec?.metric !== d.metric ||
        manifest.policy?.tenant !== tenant ||
        manifest.policy.project !== d.project ||
        policy?.tenant !== tenant ||
        policy.project !== d.project ||
        !policy.allowed_uses?.includes("training") ||
        !policy.allowed_uses.includes("evaluation") ||
        !policy.rights_ref?.trim() ||
        [
            "train.sft.jsonl",
            "train.dpo.jsonl",
            "dev.eval.jsonl",
            "test.eval.jsonl",
        ].some((k) => manifest.files?.[k] !== d.files[k])
    )
        throw new Error(
            "Saved data changed. Refresh Data and review the original upload.",
        );
    return policy.rights_ref;
}
