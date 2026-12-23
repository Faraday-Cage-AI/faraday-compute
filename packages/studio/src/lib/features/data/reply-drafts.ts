import type { InferenceEndpoint } from "../inference/types.ts";
import { independent, normalizedValue } from "./upload.ts";
import { startLabels, type LabelRow } from "./upload-labels.ts";

export type Draft = {
    model: string;
    request_id: string;
    replies: [string, string];
};
export type Drafts = Partial<Record<number, Draft>>;
export type DraftResult = { drafts: Drafts; notice: string };

export function draftModels(endpoints: InferenceEndpoint[]) {
    return endpoints.filter(
        (e) =>
            e.enabled &&
            !e.alias &&
            !e.config.trace?.consent &&
            e.digest &&
            e.budget?.can_dispatch &&
            e.budget.digest &&
            e.credential_configured !== false &&
            capacity(e) > 0,
    );
}

export function capacity(endpoint: InferenceEndpoint) {
    const amount = Number(endpoint.budget?.config.reserve_per_request_usd);
    const available = Number(endpoint.budget?.available_usd);
    if (!Number.isFinite(amount) || amount <= 0 || !Number.isFinite(available))
        return 0;
    return Math.min(
        endpoint.funded_requests ?? Infinity,
        endpoint.requests_remaining ?? Infinity,
        Math.floor(Math.round(available * 1e6) / Math.round(amount * 1e6)),
    );
}

// Keep selections bound to the displayed destination and reservation across refreshes.
export function modelId(endpoint: InferenceEndpoint) {
    return [
        endpoint.config.name,
        endpoint.digest,
        endpoint.budget?.digest,
    ].join(":");
}

export function pendingPrompts(rows: LabelRow[], index: number) {
    const key = (row: LabelRow) => normalizedValue(row.prompt);
    const seen = new Set(
        rows.filter((r, i) => i < index || r.replies).map(key),
    );
    return rows
        .slice(index)
        .filter((row) => {
            if (seen.has(key(row))) return false;
            seen.add(key(row));
            return true;
        })
        .slice(0, 10);
}

export function checkedDraft(
    row: LabelRow,
    model: string,
    id: string,
    result: Draft & { model_requests: number },
): Draft {
    if (
        result.request_id !== id ||
        result.model_requests !== 1 ||
        result.model !== model ||
        !Array.isArray(result.replies) ||
        result.replies.length !== 2 ||
        !result.replies.every((r) => typeof r === "string")
    )
        throw new Error("Unexpected response. Check request history.");
    // Check these exactly like supplied pairs, including randomized display order.
    const [reply_a, reply_b] = result.replies;
    const pair = startLabels({
        columns: ["prompt", "group", "reply_a", "reply_b"],
        inputs: [
            {
                row: row.row,
                data: {
                    prompt: row.prompt,
                    // Validate only this reply pair. The reviewed dataset
                    // still groups independent requests by normalized prompt.
                    group: row.group ?? independent,
                    reply_a,
                    reply_b,
                },
            },
        ],
    })?.rows[0]?.replies;
    if (!pair) throw new Error("Check the replies before continuing.");
    return { model, request_id: id, replies: pair };
}
