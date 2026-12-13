import { artifactsOf } from "#lib/features/data/logic.ts";
import type { StatusTone } from "#lib/format/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";

type OverviewSource = Pick<
    Studio,
    | "workspace"
    | "environments"
    | "trainingDrafts"
    | "managed"
    | "trainingRecords"
    | "reports"
    | "environmentReports"
    | "endpoints"
    | "corrections"
>;

export interface OverviewStat {
    label: string;
    value: string;
    note: string;
}

export interface TrainingReadiness {
    /** "Connected", "Local test only", "Not configured", "Not checked" or "Check failed". */
    status: string;
    tone: StatusTone;
    /** Why managed training is not ready, or "" when it is. */
    hint: string;
}

const plural = (n: number, one: string, many: string) =>
    `${n} ${n === 1 ? one : many}`;

/**
 * The four Overview figures. Every value is "—" until a workspace loads, so a workspace
 * that has not connected never reads as an empty one; a failed run read shows "—" too.
 */
export function overviewStats(s: OverviewSource): OverviewStat[] {
    const shown = (value: number | string) =>
        s.workspace ? String(value) : "—";
    const drafts = s.trainingDrafts.items.length;
    const recorded = s.trainingRecords?.items.length ?? 0;
    return [
        {
            label: "Datasets",
            value: shown(artifactsOf(s.workspace, "datasets").length),
            note: `${s.environments.items.length} workflow ${s.environments.items.length === 1 ? "environment" : "environments"}`,
        },
        {
            label: "Training runs",
            value: shown(s.managed.error ? "—" : s.managed.items.length),
            note: `${recorded} recorded · ${plural(drafts, "saved draft", "saved drafts")}`,
        },
        {
            label: "Evaluations",
            value: shown(s.reports.length + s.environmentReports.length),
            note: "Saved comparison reports",
        },
        {
            label: "Inference",
            value: shown(enabledEndpoints(s)),
            note: "Enabled endpoints · checked on request",
        },
    ];
}

export function enabledEndpoints(s: Pick<Studio, "endpoints">): number {
    return s.endpoints.filter((e) => e.enabled).length;
}

export function pendingReviews(s: Pick<Studio, "corrections">): number {
    return s.corrections.filter((c) => c.status === "pending").length;
}

/** Managed training as the Workspace status panel reports it. */
export function trainingReadiness(
    managed: Pick<Studio["managed"], "catalog" | "error">,
): TrainingReadiness {
    const { catalog, error } = managed;
    const status = error
        ? "Check failed"
        : !catalog
          ? "Not checked"
          : !catalog.available
            ? "Not configured"
            : catalog.execution === "local-qualification"
              ? "Local test only"
              : "Connected";
    return {
        status,
        tone: status === "Connected" ? "good" : "",
        hint:
            !catalog?.available || error
                ? error ||
                  catalog?.reason ||
                  "Training readiness has not been checked."
                : "",
    };
}

/** The title of the Overview's training panel. */
export function trainingPanelTitle(s: OverviewSource): string {
    return s.managed.items.length
        ? "Training runs"
        : s.trainingDrafts.items.length
          ? "Continue a draft"
          : "Training";
}
