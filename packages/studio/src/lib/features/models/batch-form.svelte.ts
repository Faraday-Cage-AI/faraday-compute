import { FormState } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import {
    batchDetailParams,
    batchPrompts,
    batchReplies,
    batchSubmitLabel,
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
 * Submitting rereads the model, sends the prompts once in one request and shows each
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
    const max = modelBatchSize(model);
    if (!max || model.id !== id)
        throw new Error(
            "This session is busy or no longer available. Refresh Models.",
        );
    const sessionModel = String(s.model);
    const outputLimit = s.max_output_tokens ?? undefined;
    const state = new FormState();
    const progress = $state({ sent: false });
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
                hint: `2 to ${max} prompts, one per line. Each reply has its own receipt.`,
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
            batchSubmitLabel(count(), max, s.request_hold_usd, progress.sent),
        onSubmit: async (values) => {
            const text = String(values.prompts ?? "");
            const prompts = batchPrompts(text);
            if (progress.sent)
                throw new Error(
                    "Check the request receipts before starting a new batch.",
                );
            if (prompts.length < 2 || prompts.length > max)
                throw new Error(`Enter 2 to ${max} prompts.`);
            const current = await read();
            if (
                !active() ||
                current.id !== id ||
                current.serving.session_id !== s.session_id ||
                modelBatchSize(current) < prompts.length
            )
                throw new Error("Session changed or busy. No prompts sent.");
            if (state.values.prompts !== text)
                throw new Error("Prompts changed. Review them before sending.");
            const items: BatchItem[] = prompts.map((prompt) => ({
                prompt,
                id: crypto.randomUUID(),
            }));
            progress.sent = true;
            let view: BatchView;
            try {
                const result = await studio.api("/v1/inference/batches", {
                    method: "POST",
                    timeoutMs: batchTimeoutMs,
                    body: JSON.stringify({
                        model: sessionModel,
                        max_tokens: values.max_tokens,
                        items,
                    }),
                });
                view = batchReplies(result, sessionModel, items);
            } catch {
                view = { kind: "receipts", ids: items.map((item) => item.id) };
            }
            if (!active()) return;
            studio.modelInventory.loaded = false;
            showBatch(studio, model, items, view);
        },
    };
    studio.openForm(request);
}
