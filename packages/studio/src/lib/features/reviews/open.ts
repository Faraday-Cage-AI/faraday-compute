import type { Studio } from "#lib/state/studio.svelte.ts";
import { capabilityLabel } from "./logic.ts";
import type { Capability, Correction } from "./types.ts";

const text = (value: unknown) =>
    value === undefined || value === null ? "" : String(value);

export function openCorrection(studio: Studio, correction: Correction): void {
    const id = text(correction.id);
    studio.openDetail({
        key: `correction:${id}`,
        title: text(correction.content?.lesson_key) || id,
        label: "Correction",
        view: "correction",
        params: { id },
    });
}

export function openCapability(studio: Studio, capability: Capability): void {
    const id = text(capability.id);
    studio.openDetail({
        key: `capability:${id}`,
        title: text(capability.content?.name) || id,
        label: capability.content?.version
            ? capabilityLabel(capability)
            : "Lesson set",
        view: "capability",
        params: { id },
    });
}

/** Shows the CLI comparison workflow, for one lesson set when its ID is given. */
export function openCompareHelp(studio: Studio, capabilityId?: string): void {
    studio.openDetail({
        key: capabilityId ? `compare-help:${capabilityId}` : "compare-help",
        title: "Compare model endpoints",
        label: "CLI workflow",
        view: "compare-help",
        ...(capabilityId ? { params: { capability: capabilityId } } : {}),
    });
}
