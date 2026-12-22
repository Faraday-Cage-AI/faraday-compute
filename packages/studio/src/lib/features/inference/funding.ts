import { budgetMoney } from "#lib/format/index.ts";
import type { InferenceEndpoint } from "./types.ts";

/** Use the operator's integer hold count. Older operators expose only endpoint slots. */
export function requestLabel(e: InferenceEndpoint): string {
    if (e.funding_limit === "unavailable") return "Balance unavailable";
    if (!e.budget) return "No shared budget";
    const count = e.funded_requests ?? e.requests_remaining;
    if (count == null) return "Usage unavailable";
    return count + (count === 1 ? " request left" : " requests left");
}

function monthlyScope(e: InferenceEndpoint): string {
    if (e.funding_limit === "project") return "Project";
    if (e.funding_limit === "workspace") return "Workspace";
    return "";
}

export function availableLabel(e: InferenceEndpoint): string {
    if (!e.budget || e.funding_limit === "unavailable") return "";
    const scope = monthlyScope(e);
    if (scope)
        return scope + " balance " + budgetMoney(e.monthly_available_usd);
    return "Shared balance " + budgetMoney(e.budget.available_usd);
}

export function fundingBlock(e: InferenceEndpoint): string {
    if (e.funding_limit === "unavailable")
        return e.budget
            ? "Can’t verify monthly usage. Refresh usage to try again."
            : "Request budget needs review. Ask the operator to verify the balance.";
    if (e.funded_requests !== 0 || !e.budget) return "";
    const scope = monthlyScope(e);
    if (!scope) return "";
    const amount = budgetMoney(e.monthly_available_usd);
    const hold = budgetMoney(e.budget.config.reserve_per_request_usd);
    return `${scope} budget has ${amount} left this month. One request needs a ${hold} hold.`;
}
