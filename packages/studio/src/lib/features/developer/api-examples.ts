import {
    apiExampleRoutes,
    apiRequestExample,
    defaultApiExampleSelection,
    type ApiExampleSelection,
    type ApiRequestExample,
} from "#lib/codegen/api-examples.js";
import { json } from "#lib/format/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { ApiPaths, ApiSchemas } from "./types.ts";

export { apiExampleRoutes };
export type { ApiExampleSelection, ApiRequestExample };

/** Connection state key of the API examples panel's choices and example identities. */
export const apiExampleStateKey = "developer.apiExample";

/** Fresh choices with new example IDs and observation time. */
export function newApiExampleSelection(): ApiExampleSelection {
    return defaultApiExampleSelection({
        timingId: crypto.randomUUID(),
        traceId: crypto.randomUUID(),
        outcomeId: crypto.randomUUID(),
        observedAt: new Date().toISOString(),
    });
}

/**
 * The panel's choices for this connection. The example IDs and observation time stay
 * fixed until disconnecting or reloading, so a copied request can be retried safely.
 * Call it when a component starts, not inside `$derived`.
 */
export function apiExampleSelection(studio: Studio): ApiExampleSelection {
    return studio.connectionState(apiExampleStateKey, newApiExampleSelection);
}

export interface ApiExampleSource {
    workspace: { tenant: string } | null;
    apiPaths: ApiPaths;
    schemas: ApiSchemas;
}

/** The example for the current choices, or null until the OpenAPI document is loaded. */
export function apiExample(
    source: ApiExampleSource,
    selection: ApiExampleSelection,
): ApiRequestExample | null {
    return apiRequestExample({
        tenant: source.workspace?.tenant,
        apiPaths: source.apiPaths,
        schemas: source.schemas,
        selection,
    });
}

/** The request file's contents, as copied and downloaded. */
export function requestJson(example: ApiRequestExample): string {
    return json(example.payload) + "\n";
}

/** The request size limit the operation declares, such as "1 MiB". */
export function requestLimit(example: ApiRequestExample): string {
    const kb = Number(example.operation["x-faraday-max-body-bytes"]) / 1024;
    return kb >= 1024 ? `${kb / 1024} MiB` : `${kb} KiB`;
}

/** Whether this trace example records timing only and so accepts no later outcomes. */
export function timingOnly(example: ApiRequestExample): boolean {
    return example.route.key === "trace" && !example.payload.consent;
}

/** What happens after the request is sent. */
export function afterSending(example: ApiRequestExample): string {
    return timingOnly(example)
        ? "Timing metadata appears in Trace inbox. No content or later outcomes are accepted for this example."
        : example.route.next;
}

/** The button text of an OpenAPI example. */
export function variantLabel(
    key: string,
    sample: { summary?: string },
): string {
    return key === "workflow"
        ? "Request + tools"
        : String(sample.summary ?? key);
}

/** The status codes the request can answer with, as a sentence list. */
export function responseCodes(example: ApiRequestExample): string {
    return [
        "201: saved.",
        "401/403: check identity and permission.",
        "413: reduce request size.",
        "422: check the fields.",
        ...(example.application
            ? ["409: inspect conflicting evidence.", "429: honor Retry-After."]
            : []),
        ...(example.route.key === "outcome"
            ? ["404: send the original trace first."]
            : []),
    ].join(" ");
}
