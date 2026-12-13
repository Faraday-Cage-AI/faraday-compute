import type { DetailViewRegistry } from "#lib/shell/detail-views.ts";

/** Budgets, holds, charge review and reconciliation. View names start with `inference-budget` or `inference-charge`. */
export const budgetDetailViews: DetailViewRegistry = {
    "inference-budgets": () => import("./budget-list-view.svelte"),
    "inference-budget": () => import("./budget-view.svelte"),
    "inference-charge-recovery": () => import("./recovery-view.svelte"),
    "inference-charge-result": () => import("./charge-result-view.svelte"),
};
