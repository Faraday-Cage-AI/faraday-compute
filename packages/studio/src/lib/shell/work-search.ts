import {
    distinguish,
    hasExport,
    modelName,
} from "#lib/features/models/identity.ts";
import { modelMethodLabel } from "#lib/features/models/session.ts";
import type { TrainedModel } from "#lib/features/models/types.ts";
import {
    managedIdQuery,
    managedMethodLabel,
    managedRunTitle,
    managedStatusLabel,
} from "#lib/features/training/managed.ts";
import type { ManagedRun } from "#lib/features/training/types.ts";

export interface WorkResult {
    action: "model" | "run";
    id: string;
    name: string;
    base?: string;
    created_at?: string;
    subtitle: string;
    type: string;
    keywords: string;
}

const normalized = (value: string) =>
    value
        .toLowerCase()
        .replace(/[-_.·\s]+/g, " ")
        .trim();

/**
 * The workspace already includes the most recent 100 runs. Search their exports
 * even before visiting Models, plus any older models loaded on that page.
 * No query leaves the browser, and the model detail always rechecks access.
 */
export function workIndex(
    runs: readonly ManagedRun[],
    models: readonly TrainedModel[],
): WorkResult[] {
    const byId = new Map<string, WorkResult>();
    function add(
        record: { id: string; created_at?: string },
        action: WorkResult["action"],
        name: string,
        base: string | undefined,
        method: string,
        type: string,
        extra: unknown[],
    ) {
        if (typeof record.id !== "string" || !record.id) return;
        const subtitle = [base !== name && base, method]
            .filter(Boolean)
            .join(" · ");
        const previous = byId.get(record.id);
        byId.set(record.id, {
            action,
            id: record.id,
            created_at: record.created_at || previous?.created_at,
            name,
            base,
            subtitle,
            type,
            keywords: normalized(
                [name, base, method, type, ...extra, previous?.keywords].join(
                    " ",
                ),
            ),
        });
    }
    for (const run of runs) {
        if (!run?.request || run.serving_from || run.evaluation_only) continue;
        const { name, model, recipe, source } = run.request;
        const saved = hasExport(run);
        add(
            run,
            saved ? "model" : "run",
            saved
                ? modelName({ name, base_model: model })
                : managedRunTitle(run),
            model,
            saved
                ? modelMethodLabel({ method: recipe?.method })
                : managedMethodLabel(run),
            saved ? "" : managedStatusLabel(run),
            [name, recipe?.method, source?.id, run.progress?.endpoint?.model],
        );
    }
    for (const model of models) {
        if (model.serving_from) continue;
        add(
            model,
            "model",
            modelName(model),
            model.base_model,
            modelMethodLabel(model),
            "",
            [
                model.name,
                model.method,
                model.source.name,
                model.source.id,
                model.serving.model,
            ],
        );
    }
    const entries = [...byId.values()];
    const labels = distinguish(entries, (entry) => entry.name);
    for (const item of entries) {
        const label = labels.get(item.id);
        if (!label) continue;
        if (item.action === "run")
            item.subtitle = [item.type, item.subtitle]
                .filter(Boolean)
                .join(" · ");
        item.type = label;
    }
    return entries;
}

export function findWork(
    index: readonly WorkResult[],
    needle: string,
): WorkResult[] {
    const phrase = normalized(needle);
    if (!phrase) return [];
    const idQuery = managedIdQuery(needle);
    const rank = (item: WorkResult) =>
        item.id.toLowerCase() === idQuery || normalized(item.name) === phrase
            ? 0
            : normalized(item.name).includes(phrase)
              ? 1
              : 2;
    return index
        .filter(
            (item) =>
                item.id.toLowerCase().includes(idQuery) ||
                item.keywords.includes(phrase),
        )
        .sort((a, b) => rank(a) - rank(b));
}
