import type { Studio } from "#lib/state/studio.svelte.ts";

/** Detail views of the trace integration guides. They take no params; keys are the view names. */
export const linkedGuideView = "trace-linked-guide";
export const otelGuideView = "trace-otel-guide";

/** The label of the OpenTelemetry guide for the chosen language. */
export const otelGuideLabel = (language: string) =>
    `OpenTelemetry · ${language === "node" ? "Node.js" : "Python"}`;

/** Shows how to follow one request across services with `traceparent`. */
export function openTraceLinkedGuide(studio: Studio): void {
    if (!studio.requireConnection()) return;
    studio.selected = { type: "trace-linked-help" };
    studio.openDetail({
        key: linkedGuideView,
        title: "Follow a request across services",
        label: "Capture from code",
        view: linkedGuideView,
    });
}

/** Shows how to export selected OpenTelemetry spans to the trace inbox. */
export function openTraceOtelGuide(studio: Studio): void {
    if (!studio.requireConnection()) return;
    studio.selected = { type: "trace-otel-help" };
    studio.openDetail({
        key: otelGuideView,
        title: "Use the traces you already collect",
        label: otelGuideLabel("python"),
        view: otelGuideView,
    });
}
