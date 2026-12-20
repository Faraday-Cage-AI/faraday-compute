import type { ManagedRun } from "#lib/features/training/types.ts";
import type { TrainedModel } from "./types.ts";

const internalName =
    /^(?:managed-)?(?:[a-f\d]{32,}|[a-f\d]{8}-(?:[a-f\d]{4}-){3}[a-f\d]{12})$/i;

/** Preserve customer names. Provider-generated identifiers belong in the details. */
export function recordName(name: string | undefined, fallback: string): string {
    const label = typeof name === "string" && name.trim();
    return label && !internalName.test(label) ? label : fallback;
}

export function modelName(model: {
    name?: string;
    base_model?: string;
}): string {
    return recordName(model.name, model.base_model || "Trained model");
}

/** Serving sessions and rechecks reuse weights. Only the original run owns a model. */
export function hasExport(run: ManagedRun): boolean {
    const kind = run.progress?.artifact?.kind;
    return (
        !run.serving_from &&
        !run.evaluation_only &&
        (kind === "causal-lm" || kind === "reward-model")
    );
}

const created = new Intl.DateTimeFormat(undefined, {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
});

export function creationTime(at?: string): string {
    if (!at) return "";
    const instant = new Date(at);
    return Number.isNaN(instant.getTime()) ? "" : created.format(instant);
}

/** Only repeated names need a qualifier. Creation time stays fixed across restarts. */
export function distinguish<T extends { id: string; created_at?: string }>(
    records: readonly T[],
    name: (record: T) => string,
): Map<string, string> {
    const groups = new Map<string, T[]>();
    for (const record of records) {
        const key = name(record).toLowerCase();
        const group = groups.get(key);
        if (group) group.push(record);
        else groups.set(key, [record]);
    }
    const labels = new Map<string, string>();
    for (const group of groups.values()) {
        if (group.length < 2) continue;
        const dates = group.map((record) => creationTime(record.created_at));
        for (const [i, record] of group.entries()) {
            const time = dates[i];
            const tied =
                !time || dates.indexOf(time) !== dates.lastIndexOf(time);
            labels.set(
                record.id,
                tied
                    ? [time, record.id.slice(-6).toUpperCase()]
                          .filter(Boolean)
                          .join(" · ")
                    : time,
            );
        }
    }
    return labels;
}

export function modelChoice(model: TrainedModel, qualifier?: string) {
    const name = modelName(model);
    return [name, qualifier, model.base_model !== name && model.base_model]
        .filter(Boolean)
        .join(" · ");
}
