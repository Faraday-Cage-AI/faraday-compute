import { exactManagedId } from "#lib/features/training/managed.ts";
import { findWork, type WorkResult } from "./work-search.ts";
import { pages, type PageRoute } from "#lib/navigation.ts";

/** What a search result opens. */
export type SearchAction =
    | "page"
    | "model"
    | "run"
    | "plan"
    | "artifact"
    | "correction"
    | "capability";

export interface SearchResult {
    action: SearchAction;
    id: string;
    name: string;
    /** The record type shown next to the name, such as "Page" or "snapshots". */
    type: string;
    /** The artifact kind, for artifacts. */
    kind?: string;
    base?: string;
    subtitle?: string;
    /** The page path, for pages. */
    route?: PageRoute;
}

/** The loaded records the palette searches. Records come from the API, so fields may be missing. */
export interface SearchSource {
    plans: readonly unknown[];
    workspace: { artifacts?: readonly unknown[] } | null;
    corrections: readonly unknown[];
    capabilities: readonly unknown[];
}

export const searchLimit = 12;
// On open, leave room for the first work item as navigation grows.
export const initialSearchLimit = Math.max(searchLimit, pages.length + 1);

/** Group headings in result order. */
export const searchGroups: { action: SearchAction; heading: string }[] = [
    { action: "page", heading: "Pages" },
    { action: "model", heading: "Trained models" },
    { action: "run", heading: "Training runs" },
    { action: "plan", heading: "Plans" },
    { action: "artifact", heading: "Data" },
    { action: "correction", heading: "Corrections" },
    { action: "capability", heading: "Lesson sets" },
];

function record(value: unknown): Record<string, unknown> {
    return value && typeof value === "object"
        ? (value as Record<string, unknown>)
        : {};
}

function text(value: unknown): string {
    return typeof value === "string"
        ? value
        : typeof value === "number"
          ? String(value)
          : "";
}

/**
 * Pages and loaded records whose name or ID contains `query`, ignoring case, in the
 * order of the palette groups, and at most `limit` of them.
 * Records without an ID are left out, since nothing could open them.
 */
export function searchWorkspace(
    source: SearchSource,
    query: string,
    work: readonly WorkResult[] = [],
    limit = query.trim() ? searchLimit : initialSearchLimit,
): SearchResult[] {
    const results: SearchResult[] = pages.map((page) => ({
        action: "page",
        id: page.id,
        name: page.label,
        type: "Page",
        route: page.route,
    }));
    const needle = query.trim().toLowerCase();
    results.push(...findWork(work, needle));
    for (const value of source.plans) {
        const plan = record(value);
        const id = text(plan.id);
        const spec = record(plan.spec);
        const kind = text(spec.kind);
        results.push({
            action: "plan",
            id,
            name: text(spec.name) || id,
            type: kind ? `${kind} plan` : "Plan",
        });
    }
    for (const value of source.workspace?.artifacts ?? []) {
        const artifact = record(value);
        const id = text(artifact.id);
        const kind = text(artifact.kind);
        results.push({
            action: "artifact",
            id,
            name: text(artifact.name) || id,
            type: kind || "Artifact",
            kind,
        });
    }
    for (const value of source.corrections) {
        const correction = record(value);
        const id = text(correction.id);
        results.push({
            action: "correction",
            id,
            name: text(record(correction.content).lesson_key) || id,
            type: "Correction",
        });
    }
    for (const value of source.capabilities) {
        const capability = record(value);
        const id = text(capability.id);
        const content = record(capability.content);
        const name = text(content.name);
        const version = text(content.version);
        results.push({
            action: "capability",
            id,
            name: name ? (version ? `${name} v${version}` : name) : id,
            type: "Lesson set",
        });
    }
    const matches = results
        .filter(
            (item) =>
                item.action === "model" ||
                item.action === "run" ||
                (item.id &&
                    `${item.name} ${item.id}`.toLowerCase().includes(needle)),
        )
        .slice(0, limit)
        .map(displayResult);
    // Only offer a lookup. Do not send search text or imply a job exists.
    if (!matches.length && limit > 0) {
        const id = exactManagedId(query);
        if (id)
            return [{ action: "run", id, name: "Look up run by ID", type: "" }];
    }
    return matches;
}

// Retain the full identifier for matching and opening a record. Only the label changes.
const generatedName =
    /^(?:[a-z][\w.-]*?[-:.])?([a-f0-9]{16,}|[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})$/i;
const fallback = {
    plan: "Plan",
    artifact: "Data file",
    correction: "Correction",
    capability: "Lesson set",
};

function displayResult(item: SearchResult): SearchResult {
    if (
        item.action === "page" ||
        item.action === "model" ||
        item.action === "run" ||
        item.id !== item.name
    )
        return item;
    const match = generatedName.exec(item.name.trim());
    if (!match) return item;
    return {
        ...item,
        name: fallback[item.action] + " · " + match[1].slice(-6).toUpperCase(),
    };
}
