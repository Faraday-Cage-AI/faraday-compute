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

// Revisions are distinct datasets, never original uploads. Only these
// training-only recipes have a reviewed parent and byte-identical holdouts.
function isAddition(d: Partial<DataArtifact>) {
    const v = d.training_variants;
    return (
        !!v &&
        !d.reviewed_upload &&
        !d.training_review &&
        d.files?.["train.dpo.jsonl"] === undefined &&
        typeof v.source_dataset === "string" &&
        digest.test(v.source_dataset) &&
        v.source_dataset !== d.id &&
        Number.isSafeInteger(v.added) &&
        v.added > 0 &&
        v.added < (d.counts?.train ?? 0) &&
        [
            "format-v1",
            "reference-v1",
            "boundary-v1",
            "reservation-v1",
            "follow-up-v1",
        ].includes(v.recipe)
    );
}

export function addedExamples(d: DataArtifact) {
    const v = d.training_variants;
    if (!v) return "";
    const kind =
        v.recipe === "follow-up-v1" ? "follow-up" : "synthetic example";
    return `+${v.added} ${kind}${v.added === 1 ? "" : "s"}`;
}

export function savedUploads(workspace: Workspace | null): SavedData[] {
    return (workspace?.artifacts ?? []).filter((item): item is SavedData => {
        const d = item as Partial<DataArtifact>;
        return (
            d.kind === "datasets" &&
            (d.training_variants
                ? isAddition(d)
                : d.reviewed_upload === true) &&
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
    if (
        pairs &&
        customer &&
        (catalog.customer_sft_only || catalog.reviewed_sft_only)
    )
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

function checkedPolicy(d: SavedData, m: ArtifactManifest, tenant: string) {
    const policy = m.sources?.[0]?.policy;
    if (m.source_eligibility?.usable !== true)
        throw new Error(
            "Review source permissions in Data before using these examples.",
        );
    if (
        m.kind !== "datasets" ||
        m.trace_source ||
        m.sources?.length !== 1 ||
        m.evidence_kind !== d.evidence_kind ||
        m.spec?.name !== d.name ||
        m.spec.metric !== d.metric ||
        m.policy?.tenant !== tenant ||
        m.policy.project !== d.project ||
        policy?.tenant !== tenant ||
        policy.project !== d.project ||
        !policy.allowed_uses?.includes("training") ||
        !policy.allowed_uses.includes("evaluation") ||
        !policy.rights_ref?.trim()
    )
        throw new Error(changed);
    const { rights_ref, approved_by, principals } = policy;
    return { rights_ref, approved_by, principals };
}

const changed =
    "Saved data changed. Refresh Data and review the original upload.";

export function verifySavedUpload(
    d: SavedData,
    manifest: ArtifactManifest,
    tenant: string,
    original?: ArtifactManifest,
) {
    const policy = checkedPolicy(d, manifest, tenant);
    if (
        manifest.id !== d.id ||
        [
            "train.sft.jsonl",
            "train.dpo.jsonl",
            "dev.eval.jsonl",
            "test.eval.jsonl",
        ].some((k) => manifest.files?.[k] !== d.files[k])
    )
        throw new Error(changed);
    if (d.training_variants) {
        if (!original || !verifiedAddition(d, manifest, original))
            throw new Error(changed);
        const prior = checkedPolicy(d, original, tenant);
        if (
            prior.rights_ref !== policy.rights_ref ||
            prior.approved_by !== policy.approved_by ||
            JSON.stringify(prior.principals) !==
                JSON.stringify(policy.principals)
        )
            throw new Error(changed);
    } else if (
        manifest.reviewed_upload !== true ||
        manifest.training_variants
    ) {
        throw new Error(changed);
    }
    return policy.rights_ref;
}

// Both manifests come from the verified artifact route. The original may
// no longer be on the same inventory page, so check it by immutable ID.
function verifiedAddition(
    d: SavedData,
    child: ArtifactManifest,
    original: ArtifactManifest,
) {
    const v = d.training_variants;
    const saved = child.training_variants;
    const snapshot = child.sources?.[0]?.id;
    const base = original.counts;
    if (!v || !saved || !snapshot || !base || !child.counts) return false;
    return (
        isAddition(d) &&
        !child.reviewed_upload &&
        !child.training_review &&
        saved.source_dataset === v.source_dataset &&
        saved.recipe === v.recipe &&
        saved.added === v.added &&
        typeof saved.approved_by === "string" &&
        !!saved.approved_by.trim() &&
        original.id === v.source_dataset &&
        original.reviewed_upload === true &&
        !original.training_variants &&
        !original.training_review &&
        digest.test(snapshot) &&
        original.sources?.[0]?.id === snapshot &&
        [original, child].every((m) => {
            const ids = m.spec?.snapshot_ids;
            return (
                Array.isArray(ids) && ids.length === 1 && ids[0] === snapshot
            );
        }) &&
        original.files["train.dpo.jsonl"] === undefined &&
        digest.test(original.files["train.sft.jsonl"]) &&
        original.files["train.sft.jsonl"] !== child.files["train.sft.jsonl"] &&
        Number.isSafeInteger(base.train) &&
        base.train > 0 &&
        child.counts.train === base.train + v.added &&
        child.counts.train === d.counts?.train &&
        ["dev", "test"].every(
            (split) =>
                Number.isSafeInteger(base[split]) &&
                base[split] > 0 &&
                base[split] === child.counts?.[split] &&
                base[split] === d.counts?.[split] &&
                original.files[`${split}.eval.jsonl`] ===
                    child.files[`${split}.eval.jsonl`],
        )
    );
}
