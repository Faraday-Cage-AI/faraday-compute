import { modelChoices } from "../model-labels.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { inferenceKeyProvider } from "../key-provider.ts";
import { openInferenceQuickstart } from "../open.ts";
import { selectedInferenceEndpoint } from "../selection.ts";
import { refreshInference, resetInferenceConversation } from "../state.ts";
import type { InferenceAlias, InferenceEndpoint } from "../types.ts";
import { checkAwsReadiness, focusPrompt } from "../playground/playground.ts";

/** A catalog card: a model name with its target, or an endpoint. */
export interface CatalogEntry {
    name: string;
    alias?: InferenceAlias;
    endpoint?: InferenceEndpoint;
}

export type CatalogStatus =
    "Configured" | "Needs attention" | "Paused" | "Use your key";

// Each view change or catalog choice increments this, so an older choice whose usage read
// finishes later cannot replace a newer one.
let opening = 0;

/** Model names first, then endpoints. */
export function inferenceCatalogEntries(
    studio: Pick<Studio, "endpoints" | "inferenceAliases">,
): CatalogEntry[] {
    return [
        ...(studio.inferenceAliases?.items ?? []).map((alias) => ({
            name: alias.name,
            alias,
            endpoint:
                alias.target ??
                studio.endpoints.find((e) => e.config.name === alias.endpoint),
        })),
        ...studio.endpoints.map((endpoint) => ({
            name: endpoint.config.name,
            endpoint,
        })),
    ];
}

/** A card's status. Configuration only, not a live provider health check. */
export function inferenceCatalogState(entry: CatalogEntry): CatalogStatus {
    const e = entry.endpoint;
    if ((entry.alias && !entry.alias.enabled) || (e && !e.enabled))
        return "Paused";
    if (
        entry.alias?.blocker ||
        !e ||
        !e.budget?.enabled ||
        !e.budget.can_dispatch ||
        e.funded_requests === 0 ||
        !e.requests_remaining
    )
        return "Needs attention";
    if (e.credential_configured === false)
        return !entry.alias && inferenceKeyProvider(e)
            ? "Use your key"
            : "Needs attention";
    return "Configured";
}

/** Entries whose name, base model or provider contains the query, ignoring case. */
export function matchingCatalogEntries(
    studio: Pick<Studio, "endpoints" | "inferenceAliases">,
    query: string,
): CatalogEntry[] {
    const needle = query.trim().toLowerCase();
    const models = new Map(modelChoices(studio).map((m) => [m.name, m.search]));
    return inferenceCatalogEntries(studio).filter((e) =>
        `${models.get(e.name) ?? ""} ${e.name} ${e.endpoint?.config.model ?? ""} ${e.endpoint?.config.provider ?? ""}`
            .toLowerCase()
            .includes(needle),
    );
}

/** Shows configured models, open models, the playground, monitoring or benchmarks. Any other value is ignored. */
export function selectInferenceView(studio: Studio, view: string): void {
    opening++;
    if (
        !["models", "browse", "playground", "monitor", "benchmarks"].includes(
            view,
        )
    )
        return;
    studio.inference.view = view;
}

/** Clears the catalog search. */
export function clearCatalogSearch(studio: Studio): void {
    opening++;
    studio.inference.catalogQuery = "";
}

/**
 * Chooses a catalog model after reading usage again. "chat" opens the playground with it
 * and, for an AWS model, checks the AWS connection; "code" opens its API example and
 * keeps the current view. Neither sends a model request or reserves budget. A choice
 * that a newer one, a disconnect or leaving the page overtook does nothing.
 */
export async function openCatalogModel(
    studio: Studio,
    name: string,
    action: "chat" | "code",
): Promise<void> {
    const chat = studio.inference;
    const epoch = studio.epoch;
    const mine = ++opening;
    if (chat.pending)
        throw new Error("Finish the current request before changing models.");
    const live = () =>
        epoch === studio.epoch &&
        mine === opening &&
        studio.page === "inference" &&
        studio.connected &&
        chat === studio.inference;
    try {
        await refreshInference(studio);
    } catch (error) {
        if (!live()) return;
        throw error;
    }
    if (!live()) return;
    if (!inferenceCatalogEntries(studio).some((e) => e.name === name))
        throw new Error("This model is no longer listed. Refresh the models.");
    const previousView = chat.view;
    if (chat.model !== name) {
        // Non-streaming works for both managed workers and external endpoints. Streaming
        // stays an opt-in once the person knows their target supports it.
        chat.stream = false;
        resetInferenceConversation(studio, name);
    }
    if (action === "code") {
        chat.view = previousView;
        openInferenceQuickstart(studio);
        return;
    }
    chat.view = "playground";
    // A connection check sends no prompt and reserves no budget. Keep it out of catalog
    // browsing and API examples; check only when the person tries a model.
    if (selectedInferenceEndpoint(studio, chat.model)?.config.aws) {
        try {
            await checkAwsReadiness(studio);
        } catch (error) {
            if (!live()) return;
            throw error;
        }
    }
    if (live()) void focusPrompt();
}
