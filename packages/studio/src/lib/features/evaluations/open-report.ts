import { short } from "#lib/format/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { EvaluationReport } from "./types.ts";

/** Opens a saved comparison report in the detail view. */
export function openReport(studio: Studio, report: EvaluationReport): void {
    const id = String(report.id ?? "");
    studio.openDetail({
        key: `report:${id}`,
        title: `Comparison ${short(id)}`,
        label: "Evaluation report",
        view: "report",
        params: { id },
    });
}
