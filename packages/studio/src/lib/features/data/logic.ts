import { filtered, labelStatus, short } from "#lib/format/index.ts";
import type { FieldValues } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type {
    DataArtifact,
    DataTab,
    MappingRole,
    PreviewField,
    SnapshotPreview,
    Workspace,
} from "./types.ts";

/** Browser imports read files up to this size; the CLI takes larger exports. */
export const importFileLimit = 1048576;
/** The server's limit on the content of one import, in characters. */
export const importContentLimit = 1048576;
/** The server's limit on the whole import request, in bytes. */
export const importRequestLimit = 2 * 1048576;

export const dataTabs: readonly DataTab[] = ["snapshots", "datasets"];

/** Source formats a dataset can be built from. */
const buildableSources = ["erp_jsonl", "erp_csv"];

/** The loaded artifacts of `kind`, such as "datasets". */
export function artifactsOf(
    workspace: Workspace | null | undefined,
    kind: string,
): DataArtifact[] {
    return ((workspace?.artifacts ?? []) as DataArtifact[]).filter(
        (a) => a.kind === kind,
    );
}

/** Every project of the loaded artifacts, plus `selected` so a chosen filter stays listed. */
export function dataProjects(
    workspace: Workspace | null | undefined,
    selected = "",
): string[] {
    const projects = [
        ...artifactsOf(workspace, "snapshots"),
        ...artifactsOf(workspace, "datasets"),
    ].map((a) => a.project ?? "");
    return [...new Set([...projects, selected].filter(Boolean))].sort();
}

/** The text the filter searches: name, project and ID. */
export const dataFilterText = (a: DataArtifact) =>
    `${a.name ?? ""} ${a.project ?? ""} ${a.id}`;

/** The loaded artifacts of the current tab that match the text and project filters. */
export function matchingData(
    workspace: Workspace | null | undefined,
    tab: string,
    filter: string,
    project: string,
): DataArtifact[] {
    return filtered(artifactsOf(workspace, tab), dataFilterText, filter).filter(
        (a) => !project || a.project === project,
    );
}

/** Switches the Data tab and clears the text filter. Ignores unknown tabs. */
export function selectDataTab(studio: Studio, tab: string): void {
    if (!(dataTabs as readonly string[]).includes(tab)) return;
    studio.dataTab = tab;
    studio.filter = "";
}

/** Clears the text and project filters. Sends nothing; the loaded list shows again. */
export function clearDataFilters(studio: Studio): void {
    studio.filter = "";
    studio.consoleLists.data.project = "";
}

/** "JSONL" or "CSV" for imported sources. */
export function sourceTypeLabel(kind: unknown): string {
    return String(kind ?? "")
        .replace("erp_", "")
        .toUpperCase();
}

/** All records counted in an artifact summary. */
export function recordTotal(counts: Record<string, number> | undefined) {
    return Object.values(counts ?? {}).reduce((n, v) => n + Number(v), 0);
}

/** "12 / 4 / 4" from train/dev/test counts. */
export function splitCounts(counts: Record<string, number> | undefined) {
    return `${counts?.train ?? 0} / ${counts?.dev ?? 0} / ${counts?.test ?? 0}`;
}

export const metricLabels: Record<string, string> = {
    exact_match: "Exact text",
    json_match: "JSON structure",
};

export function metricLabel(metric: unknown): string {
    return metricLabels[String(metric)] ?? labelStatus(metric);
}

/** Imported snapshots a dataset can be built from. */
export function buildableSnapshots(
    workspace: Workspace | null | undefined,
): DataArtifact[] {
    return artifactsOf(workspace, "snapshots").filter((a) =>
        buildableSources.includes(String(a.source_kind)),
    );
}

export function snapshotOption(a: DataArtifact) {
    return {
        value: a.id,
        label: `${a.name ?? ""} · ${short(a.id)} · ${a.evidence_kind ?? ""}`,
    };
}

export const mappingRoles: readonly MappingRole[] = [
    "input_field",
    "target_field",
    "group_field",
    "rejected_field",
];

/** Fields every preview has, in the first preview's order. */
export function sharedFields(previews: readonly SnapshotPreview[]) {
    const [first, ...rest] = previews;
    if (!first) return [];
    return first.fields.filter((f) =>
        rest.every((p) => p.fields.some((other) => other.path === f.path)),
    );
}

/**
 * The mapping every preview suggests alike. A role or metric the previews disagree on,
 * or that one lacks, is left blank for the person to choose.
 */
export function agreedSuggestions(
    previews: readonly SnapshotPreview[],
): Record<MappingRole, string> & { metric: string } {
    const agreed = (role: MappingRole | "metric") => {
        const guess = previews[0]?.suggestions[role];
        return guess && previews.every((p) => p.suggestions[role] === guess)
            ? guess
            : "";
    };
    return {
        input_field: agreed("input_field"),
        target_field: agreed("target_field"),
        group_field: agreed("group_field"),
        rejected_field: agreed("rejected_field"),
        metric: agreed("metric"),
    };
}

/** "input (string), expected (object, string)". */
export function fieldList(fields: readonly PreviewField[]): string {
    return fields.map((f) => `${f.path} (${f.types.join(", ")})`).join(", ");
}

const list = (value: unknown) =>
    String(value ?? "")
        .split(",")
        .map((x) => x.trim())
        .filter(Boolean);

/**
 * Reads a chosen export as text, with its format from the file name. Rejects files over
 * 1 MiB, which need the CLI.
 */
export async function readSourceFile(
    file: Blob & { name: string },
): Promise<{ content: string; kind: "erp_jsonl" | "erp_csv" }> {
    if (file.size > importFileLimit)
        throw new Error(
            "Choose a file up to 1 MiB. Use the CLI for larger exports.",
        );
    return {
        content: await file.text(),
        kind: file.name.toLowerCase().endsWith(".csv")
            ? "erp_csv"
            : "erp_jsonl",
    };
}

/** The `POST /v1/data/imports` body from the import form's values. */
export function importBody(values: FieldValues) {
    return {
        name: values.name,
        project: values.project,
        kind: values.kind,
        id_field: values.id_field,
        content: values.content,
        include_fields: list(values.include_fields),
        evidence_kind: values.evidence_kind,
        approved_by: values.approved_by,
        rights_ref: values.rights_ref,
        principals: list(values.principals),
        approved_for_training_and_evaluation: values.approved === true,
    };
}

/** Why an import body is over the server's limits, or "" when it fits. */
export function importTooLarge(body: { content?: unknown }): string {
    if (String(body.content ?? "").length > importContentLimit)
        return "Records must be at most 1 MiB. Use the CLI for larger exports.";
    if (
        new TextEncoder().encode(JSON.stringify(body)).length >
        importRequestLimit
    )
        return "The import request is larger than 2 MiB. Use the CLI for larger exports.";
    return "";
}

/** The `POST /v1/data/datasets` body from the build form's values. */
export function buildBody(values: FieldValues) {
    const ids = Array.isArray(values.snapshot_ids) ? values.snapshot_ids : [];
    if (!ids.length) throw new Error("Select at least one source snapshot.");
    const rejected = String(values.rejected_field ?? "").trim();
    return {
        name: values.name,
        snapshot_ids: ids,
        input_field: values.input_field,
        target_field: values.target_field,
        group_field: values.group_field,
        ...(rejected ? { rejected_field: rejected } : {}),
        metric: values.metric,
        train_fraction: Number(values.train_fraction),
        dev_fraction: Number(values.dev_fraction),
        ...(values.split_seed ? { split_seed: values.split_seed } : {}),
    };
}

/** The API path of an artifact file, such as "manifest.json". */
export function artifactFilePath(kind: string, id: string, filename: string) {
    return `/v1/data/artifacts/${encodeURIComponent(kind)}/${encodeURIComponent(id)}/files/${encodeURIComponent(filename)}`;
}

/** The hex SHA-256 of `blob`. */
export async function sha256(blob: Blob): Promise<string> {
    const digest = await crypto.subtle.digest(
        "SHA-256",
        await blob.arrayBuffer(),
    );
    return [...new Uint8Array(digest)]
        .map((n) => n.toString(16).padStart(2, "0"))
        .join("");
}
