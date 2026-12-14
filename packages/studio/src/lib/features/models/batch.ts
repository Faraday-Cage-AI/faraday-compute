/** One prompt of a batch and the request id its receipt carries. */
export interface BatchItem {
    prompt: string;
    id: string;
}

export interface BatchReply {
    /** The request id of the reply's receipt. */
    id: string;
    /** "Reply 2", with " · Output limit reached" when the reply was cut off. */
    label: string;
    text: string;
}

/** What the `model-batch` detail view shows: confirmed replies, or ids to look up. */
export type BatchView =
    | { kind: "results"; replies: BatchReply[] }
    | {
          kind: "receipts";
          ids: string[];
          replies?: BatchReply[];
          unsent?: number;
      };
/** Milliseconds a batch request may take before Studio stops waiting for its reply. */
export const batchTimeoutMs = 130000;

/** The nonblank lines of `text`, each kept as typed. */
export function batchPrompts(text: string): string[] {
    return text.split(/\r?\n/).filter((line) => line.trim());
}

/** A paste can span calls only with an explicit budget and session allowance.
 * Width two cannot cover arbitrary odd lists with the batch-only API.
 */
export function pasteLimit(
    width: number,
    requests?: number | null,
    budget?: number | null,
): number {
    if (width < 2 || !Number.isSafeInteger(width)) return 0;
    if (requests == null || budget == null) return width;
    if (!Number.isSafeInteger(requests) || !Number.isSafeInteger(budget))
        return 0;
    return Math.max(0, Math.min(width === 2 ? 2 : 128, requests, budget));
}

/** Fill the GPU first. Borrow one prompt for a final pair instead of a lone call. */
export function batchSizes(count: number, width: number): number[] {
    if (
        !Number.isSafeInteger(count) ||
        count < 2 ||
        count > 128 ||
        !Number.isSafeInteger(width) ||
        width < 2 ||
        (width === 2 && count % 2)
    )
        return [];
    const sizes: number[] = [];
    while (count > 0) {
        const n = count === width + 1 ? width - 1 : Math.min(width, count);
        sizes.push(n);
        count -= n;
    }
    return sizes;
}

/** Whether the complete paste fits the reviewed allowance. */
export function canRunBatch(
    count: number,
    max: number,
    sent: boolean,
): boolean {
    return !sent && count >= 2 && count <= max;
}

/** The hold for `count` requests in dollars, without trailing zeros, such as "0.012". */
export function batchHold(count: number, hold: unknown): string {
    return (count * Number(hold))
        .toFixed(6)
        .replace(/0+$/, "")
        .replace(/\.$/, "");
}

/** "Run 3 prompts · $0.03 hold" while the prompts can be sent, otherwise "Run batch". */
export function batchSubmitLabel(
    count: number,
    max: number,
    hold: unknown,
    sent: boolean,
    width = max,
): string {
    const calls = batchSizes(count, width).length;
    if (!calls || !canRunBatch(count, max, sent)) return "Run batch";
    const groups = calls > 1 ? ` · ${calls} batches` : "";
    return `Run ${count} prompts${groups} · $${batchHold(count, hold)} hold`;
}

interface BatchRow {
    id?: unknown;
    model?: unknown;
    choices?: {
        message?: { content?: unknown };
        finish_reason?: unknown;
    }[];
}

/**
 * The replies of a batch, in the order of `items`. Throws unless the reply names
 * `model` and holds one row per item, each with that item's id, the same model and text.
 */
export function batchReplies(
    result: unknown,
    model: string,
    items: readonly { id: string }[],
    offset = 0,
): BatchView & { kind: "results" } {
    const r = result as { model?: unknown; items?: unknown } | null;
    if (
        !r ||
        r.model !== model ||
        !Array.isArray(r.items) ||
        r.items.length !== items.length
    )
        throw new Error("Incomplete batch");
    const replies = (r.items as (BatchRow | null)[]).map((row, index) => {
        const choice = row?.choices?.[0];
        const text = choice?.message?.content;
        if (
            !row ||
            row.id !== items[index].id ||
            row.model !== model ||
            typeof text !== "string"
        )
            throw new Error("Unmatched batch receipt");
        const ended =
            choice?.finish_reason === "length" ? " · Output limit reached" : "";
        return {
            id: items[index].id,
            label: `Reply ${offset + index + 1}${ended}`,
            text,
        };
    });
    return { kind: "results", replies };
}

/** Detail params that carry `view` for the `model-batch` detail view. */
export function batchDetailParams(view: BatchView): Record<string, string> {
    return view.kind === "results"
        ? { kind: "results", replies: JSON.stringify(view.replies) }
        : {
              kind: "receipts",
              ids: JSON.stringify(view.ids),
              ...(view.replies?.length
                  ? { replies: JSON.stringify(view.replies) }
                  : {}),
              ...(view.unsent ? { unsent: String(view.unsent) } : {}),
          };
}

const isString = (value: unknown): value is string => typeof value === "string";

/** Reads `batchDetailParams` back. Unreadable params show as receipts without ids. */
export function batchView(
    params: Record<string, string> | undefined,
): BatchView {
    try {
        if (params?.kind === "results") {
            const replies: unknown = JSON.parse(params.replies ?? "");
            if (
                Array.isArray(replies) &&
                replies.every(
                    (r) =>
                        r &&
                        isString(r.id) &&
                        isString(r.label) &&
                        isString(r.text),
                )
            )
                return { kind: "results", replies };
        } else if (params?.kind === "receipts") {
            const ids: unknown = JSON.parse(params?.ids ?? "");
            if (Array.isArray(ids) && ids.every(isString)) {
                const prior =
                    params.replies &&
                    batchView({ kind: "results", replies: params.replies });
                const unsent = Number(params.unsent);
                return {
                    kind: "receipts",
                    ids,
                    ...(prior && prior.kind === "results"
                        ? { replies: prior.replies }
                        : {}),
                    ...(Number.isSafeInteger(unsent) && unsent > 0
                        ? { unsent }
                        : {}),
                };
            }
        }
    } catch {
        // Falls through to the empty receipts view below.
    }
    return { kind: "receipts", ids: [] };
}
