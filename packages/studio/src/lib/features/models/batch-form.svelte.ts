import { FormState } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import {
    batchDetailParams,
    batchOrder,
    batchPrompts,
    batchReplies,
    batchSubmitLabel,
    batchSizes,
    pasteLimit,
    type BatchReply,
    batchTimeoutMs,
    canRunBatch,
    type BatchItem,
    type BatchView,
} from "./batch.ts";
import { validateInventoryModel } from "./inventory.ts";
import { modelBatchSize, warmCost } from "./session.ts";
import type { TrainedModel } from "./types.ts";

function showBatch(
    studio: Studio,
    model: TrainedModel,
    items: readonly BatchItem[],
    view: BatchView,
): void {
    studio.openDetail({
        key: `model-batch:${items[0].id}`,
        title:
            view.kind === "results" ? "Batch results" : "Check batch receipts",
        label:
            view.kind === "results"
                ? `${model.name} · ${items.length} replies`
                : model.name,
        view: "model-batch",
        params: batchDetailParams(view),
    });
}

/**
 * Opens the batch form for a ready session that is idle and takes at least two prompts.
 * Submitting rereads the model, sends each group once to the same session and shows each
 * reply with its receipt id. When the reply cannot be confirmed it shows the ids to check
 * in Inference instead. Nothing is retried, and the replies are kept only in the detail
 * view that shows them.
 */
export async function openModelBatch(
    studio: Studio,
    id: string,
): Promise<void> {
    const epoch = studio.epoch;
    const generation = studio.viewGeneration;
    const read = async () =>
        validateInventoryModel(
            await studio.api(`/v1/trained-models/${encodeURIComponent(id)}`),
        );
    const model = await read();
    if (
        !studio.connected ||
        epoch !== studio.epoch ||
        generation !== studio.viewGeneration ||
        studio.page !== "models"
    )
        return;
    const s = model.serving;
    const width = modelBatchSize(model);
    const max = pasteLimit(
        width,
        s.requests_remaining,
        s.budget_requests_remaining,
    );
    if (max < 2 || model.id !== id)
        throw new Error(
            "This session is busy or no longer available. Refresh Models.",
        );
    const sessionModel = String(s.model);
    const outputLimit = s.max_output_tokens ?? undefined;
    const state = new FormState();
    const progress = $state({ sent: false, completed: 0, total: 0 });
    const count = () => batchPrompts(String(state.values.prompts ?? "")).length;
    const active = () =>
        epoch === studio.epoch && studio.connected && studio.form === request;

    const rate = warmCost(s);
    const request: FormRequest = {
        title: "Run batch",
        description: `${model.name} · Reuse running GPU${rate ? ` · ${rate}` : ""}`,
        fields: [
            {
                name: "prompts",
                label: "Prompts",
                type: "textarea",
                rows: 6,
                required: true,
                maxLength: 128000,
                placeholder: "Enter one prompt per line",
                hint:
                    max > width
                        ? `2 to ${max} prompts, one per line. Groups of up to ${width} can run by length. Replies and receipts stay in input order.`
                        : `2 to ${max} prompts, one per line. Each reply has its own receipt.`,
            },
            {
                name: "max_tokens",
                label: "Output tokens per reply",
                type: "number",
                min: 1,
                max: outputLimit,
                value: Math.min(96, outputLimit ?? 96),
                required: true,
                step: 1,
                advanced: true,
            },
        ],
        state,
        canSubmit: () => canRunBatch(count(), max, progress.sent),
        submitLabel: () =>
            progress.sent
                ? `${progress.completed} of ${progress.total} replies`
                : batchSubmitLabel(
                      count(),
                      max,
                      s.request_hold_usd,
                      false,
                      width,
                  ),
        onSubmit: async (values) => {
            const text = String(values.prompts ?? "");
            const prompts = batchPrompts(text);
            if (progress.sent)
                throw new Error(
                    "Check the request receipts before starting a new batch.",
                );
            if (prompts.length < 2 || prompts.length > max)
                throw new Error(`Enter 2 to ${max} prompts.`);
            const sizes = batchSizes(prompts.length, width);
            const current = await read();
            const fresh = current.serving;
            const available = modelBatchSize(current);
            if (
                !active() ||
                progress.sent ||
                current.id !== id ||
                current.serving.session_id !== s.session_id ||
                fresh.model !== sessionModel ||
                Number(fresh.request_hold_usd) !== Number(s.request_hold_usd) ||
                fresh.max_output_tokens !== s.max_output_tokens ||
                !sizes.length ||
                available < sizes[0] ||
                pasteLimit(
                    available,
                    fresh.requests_remaining,
                    fresh.budget_requests_remaining,
                ) < prompts.length
            )
                throw new Error("Session changed or busy. No prompts sent.");
            if (state.values.prompts !== text)
                throw new Error("Prompts changed. Review them before sending.");
            const items: BatchItem[] = prompts.map((prompt) => ({
                prompt,
                id: crypto.randomUUID(),
            }));
            progress.sent = true;
            progress.total = items.length;
            const order = batchOrder(prompts, sizes);
            const confirmed: (BatchReply | undefined)[] = [];
            const replies = () =>
                confirmed.filter((reply) => reply !== undefined);
            // Every POST uses the original session ID. The server rechecks the
            // budget, source, lease and destination for each group.
            for (const size of sizes) {
                if (!active()) return;
                const positions = order.slice(
                    progress.completed,
                    progress.completed + size,
                );
                const group = positions.map((i) => items[i]);
                try {
                    const result = await studio.api("/v1/inference/batches", {
                        method: "POST",
                        timeoutMs: batchTimeoutMs,
                        body: JSON.stringify({
                            model: sessionModel,
                            max_tokens: values.max_tokens,
                            items: group,
                        }),
                    });
                    const chunk = batchReplies(
                        result,
                        sessionModel,
                        group,
                        positions,
                    );
                    chunk.replies.forEach((reply, index) => {
                        confirmed[positions[index]] = reply;
                    });
                    progress.completed += group.length;
                } catch {
                    if (!active()) return;
                    studio.modelInventory.loaded = false;
                    const remaining = order.slice(progress.completed + size);
                    showBatch(studio, model, items, {
                        kind: "receipts",
                        replies: replies(),
                        ids: group.map((item) => item.id),
                        checkNumbers: positions.map((i) => i + 1),
                        unsent: remaining.length,
                        unsentNumbers: remaining
                            .map((i) => i + 1)
                            .sort((a, b) => a - b),
                    });
                    return;
                }
            }
            if (!active()) return;
            studio.modelInventory.loaded = false;
            showBatch(studio, model, items, {
                kind: "results",
                replies: replies(),
            });
        },
    };
    studio.openForm(request);
}
