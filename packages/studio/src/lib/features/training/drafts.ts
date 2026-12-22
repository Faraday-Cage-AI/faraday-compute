import type { LearningDraft, ManagedCatalog, ManagedRun } from "./types.ts";
import {
    isTrainingMethod,
    isWorkflowMethod,
    trainingMethod,
    type TrainingMethod,
} from "./methods.ts";

/** The reviewed data a saved draft trains on, as the server recorded it. */
export interface DraftSource {
    id: string;
    kind: string;
    name: string;
    evidence_kind?: string;
    counts?: { train?: number; dev?: number; test?: number };
    file?: string;
    sha256?: string;
    policies?: { project?: string; [key: string]: unknown }[];
    [key: string]: unknown;
}

/** A learning draft as `/v1/training-drafts` returns it. Lists leave out `source`. */
export interface DraftRecord {
    id: string;
    digest: string;
    revision: number;
    created_at?: string;
    updated_at?: string;
    spec: {
        name: string;
        method: string;
        max_steps?: number;
        model_choice?: string | null;
        source?: { kind: string; id: string } | null;
        [key: string]: unknown;
    };
    source?: DraftSource | null;
    /** What still has to be chosen before compute can be connected, first one first. */
    missing?: string[];
    ready_for_setup?: boolean;
    improvement_target?: "local" | "aws";
    plan_id?: string | null;
    status?: string;
    [key: string]: unknown;
}

/** Whether the draft can start a managed run, from `/v1/managed-runs/drafts/<id>`. */
export interface DraftReadiness {
    id?: string;
    digest: string;
    revision?: number;
    ready?: boolean;
    blockers?: string[];
    items?: ManagedRun[];
    truncated?: boolean;
}

/** One entry of a draft's revision history. */
export interface DraftEvent {
    at: string;
    action: string;
    actor: string;
    detail: { run_id?: string; revision?: number; plan_id?: string };
}

/** The text the drafts search matches. */
export function draftFilterText(d: DraftRecord): string {
    return `${d.spec.name} ${d.spec.method} ${d.spec.model_choice || ""} ${d.id}`;
}

/** What the drafts table suggests doing next. */
export function draftNextStep(
    d: DraftRecord,
    catalog: ManagedCatalog | null,
): string {
    if (d.missing?.[0]) return d.missing[0];
    if (d.improvement_target === "local") return "Review local trials";
    if (d.improvement_target === "aws") return "Review AWS trials";
    if (catalog?.customer_setup_only) return "Verify compute";
    return catalog?.available ? "Review training setup" : "Set up compute";
}

/** The method's short name, such as "Preferences", or the raw name for unknown ones. */
export function draftMethodName(method: string): string {
    return isTrainingMethod(method) ? trainingMethod(method).short : method;
}

export interface DraftRunRow {
    run: ManagedRun;
    revision: string;
    /** The run used an earlier revision of the draft. */
    earlier: boolean;
}

export interface DraftRunsView {
    runs: DraftRunRow[];
    truncated: boolean;
    /** The readiness answer is about this draft's saved revision. */
    current: boolean;
    blockers: string[];
    /** "Start training run" is enabled. */
    canStart: boolean;
}

/**
 * The runs started from a draft and whether another can start. A readiness answer for
 * another revision, any blocker or an interrupted submission keeps starting disabled.
 */
export function draftRunsView(
    draft: Pick<DraftRecord, "digest">,
    readiness: DraftReadiness,
    pending: boolean,
): DraftRunsView {
    const current = readiness.digest === draft.digest;
    const blockers = current
        ? (readiness.blockers ?? [])
        : ["This draft changed. Reopen it to review the latest choices."];
    return {
        runs: (readiness.items ?? []).map((run) => ({
            run,
            revision: String(run.learning_draft?.revision ?? ""),
            earlier: run.learning_draft?.digest !== draft.digest,
        })),
        truncated: Boolean(readiness.truncated),
        current,
        blockers,
        canStart:
            current && readiness.ready === true && !blockers.length && !pending,
    };
}

export type DraftEventLink =
    { kind: "run"; id: string } | { kind: "text"; text: string };

/** What an event's row links to: the run it started, or its revision or job plan. */
export function draftEventLink(event: DraftEvent): DraftEventLink {
    const detail = event.detail ?? {};
    if (detail.run_id) return { kind: "run", id: detail.run_id };
    if (detail.revision)
        return { kind: "text", text: `Revision ${detail.revision}` };
    return {
        kind: "text",
        text: `Job ${String(detail.plan_id ?? "").slice(0, 10)}`,
    };
}

/** The CLI commands that show, update and plan the draft. */
export function draftCommands(d: Pick<DraftRecord, "id" | "digest">): string {
    return [
        `faraday train show ${d.id}`,
        `faraday train update ${d.id} choices.json --expected-digest ${d.digest}`,
        `faraday train plan ${d.id} compute.json --expected-digest ${d.digest}`,
    ].join("\n");
}

/** A dataset or workflow environment a draft can train on. */
export interface PreparedSource {
    id: string;
    kind: "datasets" | "environments";
    name: string;
    files: Record<string, unknown>;
    trainExamples: number;
    evidenceKind: string;
}

interface PreparedInputs {
    workspace: { artifacts?: Record<string, unknown>[] } | null;
    environments: { items: Record<string, unknown>[] };
    selected?: { type: string; id?: string; [key: string]: unknown } | null;
}

function record(value: unknown): Record<string, unknown> {
    return typeof value === "object" && value !== null
        ? (value as Record<string, unknown>)
        : {};
}

function prepared(
    item: Record<string, unknown>,
    kind: PreparedSource["kind"],
): PreparedSource {
    const spec = record(item.spec);
    return {
        id: String(item.id),
        kind,
        name: String(item.name ?? spec.name ?? item.id),
        files: record(item.files),
        trainExamples: Number(record(item.counts).train ?? 0),
        evidenceKind: String(item.evidence_kind ?? ""),
    };
}

/**
 * Prepared datasets, then workflow environments. An environment open in the detail view
 * that `datasetId` names is added when the environment list does not have it yet.
 */
export function preparedSources(
    source: PreparedInputs,
    datasetId = "",
): PreparedSource[] {
    const items = [
        ...(source.workspace?.artifacts ?? [])
            .filter((a) => a.kind === "datasets")
            .map((a) => prepared(a, "datasets")),
        ...source.environments.items.map((e) => prepared(e, "environments")),
    ];
    const opened = record(source.selected?.record);
    if (
        datasetId &&
        (source.selected?.type === "environment" ||
            source.selected?.type === "environments") &&
        opened.id === datasetId &&
        !items.some((item) => item.id === datasetId)
    )
        items.push(prepared(opened, "environments"));
    return items;
}

export const sourceValue = (s: { kind: string; id: string }) =>
    `${s.kind}:${s.id}`;

/** The select label of a prepared source. */
export function preparedLabel(s: PreparedSource): string {
    const kind = s.kind === "datasets" ? "Dataset" : "Environment";
    return [
        s.name,
        kind,
        s.id.slice(0, 10),
        s.trainExamples + " training examples",
        s.evidenceKind,
    ].join(" · ");
}

/** Whether `method` can train on `s`: it has the method's file, and workflows need an environment. */
export function preparedFits(s: PreparedSource, method: unknown): boolean {
    return (
        Boolean(s.files[trainingMethod(method).file]) &&
        (!isWorkflowMethod(method) || s.kind === "environments")
    );
}

/** A one-shot request to collect data for an exact, still-empty draft revision. */
export interface DraftTarget {
    id: string;
    digest: string;
    name: string;
    method: string;
}

export function needsDataset(
    draft: Pick<LearningDraft, "source" | "spec">,
): boolean {
    return (
        draft.spec.source === null &&
        !draft.source &&
        isTrainingMethod(draft.spec.method) &&
        !isWorkflowMethod(draft.spec.method)
    );
}

export function acceptsDataset(
    draft: Pick<LearningDraft, "source" | "spec">,
    source: PreparedSource,
): boolean {
    return (
        source.kind === "datasets" &&
        needsDataset(draft) &&
        preparedFits(source, draft.spec.method)
    );
}

/** Training labels have a shorter, stricter format than dataset names. */
export function runLabel(sourceName: string) {
    const label = sourceName.replace(/-+/g, "-").slice(0, 20).replace(/-$/, "");
    return /^[a-z][a-z0-9-]*$/.test(label) ? label : "training";
}

/** The spec a new draft starts from: the selected data's name, or a previous draft's spec. */
export function startingSpec(
    previous: Pick<DraftRecord, "spec"> | null | undefined,
    sources: readonly PreparedSource[],
    datasetId: string,
    method: TrainingMethod,
): DraftRecord["spec"] {
    if (previous) return previous.spec;
    const selected = sources.find((s) => s.id === datasetId);
    return {
        name: selected ? runLabel(selected.name) : "",
        method,
        source: selected ? { kind: selected.kind, id: selected.id } : null,
        model_choice: null,
        max_steps: 100,
    };
}
