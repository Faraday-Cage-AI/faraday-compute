import type { Studio } from "#lib/state/studio.svelte.ts";
import { openTrace } from "../open.ts";
import { traceTitle } from "./trace.ts";
import type { TraceDetail } from "./types.ts";

/** Opens "Withdraw captured content" for the displayed trace, then shows the trace. */
export function revokeTrace(studio: Studio, record: TraceDetail): boolean {
    return studio.openForm({
        title: "Withdraw captured content",
        description:
            "This removes the inbox content and review, and blocks new downloads, benchmarks and managed training linked to this trace. Already-authorized work, external copies, models and backups need separate review.",
        fields: [
            {
                name: "reason",
                label: "Reason",
                options: [
                    {
                        value: "consent_withdrawn",
                        label: "Permission withdrawn",
                    },
                    { value: "not_useful", label: "No longer needed" },
                    {
                        value: "incorrect_capture",
                        label: "Captured incorrectly",
                    },
                ],
                required: true,
            },
            {
                name: "confirm",
                label: "Remove the stored content and block new linked use",
                type: "checkbox",
                required: true,
            },
        ],
        submitLabel: "Withdraw content",
        danger: true,
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            await studio.post(
                `/v1/traces/${encodeURIComponent(record.id)}/revoke`,
                { digest: record.digest, reason: values.reason },
            );
            await studio.refresh();
            if (studio.epoch !== epoch) return;
            openTrace(studio, { id: record.id, title: traceTitle(record) });
            studio.notify(
                "Content withdrawn. New linked use is blocked; review existing work and copies.",
            );
        },
    });
}
