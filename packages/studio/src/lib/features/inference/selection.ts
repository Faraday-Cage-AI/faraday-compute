import { modelLabels } from "./model-labels.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { InferenceEndpoint } from "./types.ts";

/**
 * The model the playground starts with when none is chosen: the first enabled endpoint
 * with a key or AWS IAM, else the first endpoint, else "".
 */
export function defaultInferenceModel(
    endpoints: readonly InferenceEndpoint[],
): string {
    const ready = endpoints.find(
        (e) =>
            e.enabled &&
            e.funded_requests !== 0 &&
            (e.credential_configured || e.config.aws),
    );
    return (ready ?? endpoints[0])?.config.name ?? "";
}

/**
 * The endpoint behind the chosen model. A model name resolves to its target with `alias`
 * set; undefined when nothing matches or a name's target is missing.
 */
export function selectedInferenceEndpoint(
    studio: Pick<Studio, "endpoints" | "inferenceAliases">,
    model: string,
): InferenceEndpoint | undefined {
    const alias = studio.inferenceAliases?.items.find((a) => a.name === model);
    if (alias) {
        const target =
            alias.target ??
            studio.endpoints.find((e) => e.config.name === alias.endpoint);
        return target ? { ...target, alias } : undefined;
    }
    return studio.endpoints.find((e) => e.config.name === model);
}

export interface InferenceModelOption {
    value: string;
    label: string;
}

/** The model chooser's groups: model names first, then endpoints. */
export function inferenceModelOptions(
    studio: Pick<Studio, "endpoints" | "inferenceAliases">,
): { names: InferenceModelOption[]; endpoints: InferenceModelOption[] } {
    const label = modelLabels(studio);
    return {
        names: (studio.inferenceAliases?.items ?? []).map((a) => ({
            value: a.name,
            label: `${a.name}${a.blocker ? " · Unavailable" : ""}`,
        })),
        endpoints: studio.endpoints.map((e) => ({
            value: e.config.name,
            label: `${label(e.config.name)}${e.enabled ? "" : " · Disabled"}`,
        })),
    };
}
