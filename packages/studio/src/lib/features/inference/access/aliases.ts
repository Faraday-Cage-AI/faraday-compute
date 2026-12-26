import { modelLabels } from "../model-labels.ts";
import { goto } from "$app/navigation";
import { resolve } from "$app/paths";
import {
    slugField,
    type FieldSpec,
    type FieldValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { openInferenceAlias } from "../open.ts";
import { fundingBlock, requestLabel } from "../funding.ts";
import { refreshInference, resetInferenceConversation } from "../state.ts";
import type { InferenceAlias, InferenceEndpoint } from "../types.ts";
import type { AliasDraft, AliasVersion } from "./types.ts";

/** Detail views of model names besides the shared `inference-aliases` and `inference-alias`. */
export const aliasReviewView = "inference-alias-review";
export const aliasHistoryView = "inference-alias-history";
export const aliasUnconfirmedView = "inference-alias-unconfirmed";
export const aliasEndpointView = "inference-alias-endpoint-required";

const label = "Model names";

const path = (name: string) =>
    `/v1/inference/aliases/${encodeURIComponent(name)}`;

/** "Paused", "Unavailable" or "Active". */
export function aliasStatus(
    alias: Pick<InferenceAlias, "enabled" | "blocker">,
) {
    return !alias.enabled ? "Paused" : alias.blocker ? "Unavailable" : "Active";
}

export const aliasTone = (
    alias: Pick<InferenceAlias, "enabled" | "blocker">,
) => (alias.enabled && !alias.blocker ? ("good" as const) : ("warn" as const));

export const currentAlias = (studio: Studio) =>
    studio.inference.aliasRecord as InferenceAlias | null;

export const pendingAliasChange = (studio: Studio) =>
    studio.inference.aliasDraft as AliasDraft | null;

const reasonField = (extra: Partial<FieldSpec> = {}): FieldSpec => ({
    name: "reason",
    label: "Reason",
    type: "textarea",
    rows: 2,
    required: true,
    maxLength: 1000,
    ...extra,
});

const messageOf = (error: unknown) =>
    error instanceof Error ? error.message : String(error);

let confirmed: { epoch: number; record: InferenceAlias } | null = null;

/**
 * The version a write just confirmed, handed once to the model name view so that it
 * shows the server's answer instead of reading the name again.
 */
export function takeConfirmedAlias(
    studio: Studio,
    name: string,
): InferenceAlias | null {
    const held = confirmed;
    if (!held || held.record.name !== name) return null;
    confirmed = null;
    return held.epoch === studio.epoch ? held.record : null;
}

/** Shows `record` as the current version of its model name. */
export function showInferenceAlias(studio: Studio, record: InferenceAlias) {
    studio.inference.aliasRecord = record;
    confirmed = { epoch: studio.epoch, record };
    openInferenceAlias(studio, record.name);
}

/** Endpoints a model name may point at: enabled, with a budget, in the name's project. */
export function aliasTargets(
    endpoints: readonly InferenceEndpoint[],
    current: InferenceAlias | null,
): InferenceEndpoint[] {
    return endpoints.filter(
        (e) =>
            e.enabled &&
            e.budget &&
            (!current || e.budget.config.project === current.project),
    );
}

/** The create or switch form. */
export function aliasFields(
    endpoints: readonly InferenceEndpoint[],
    current: InferenceAlias | null,
    preferred = "",
    label = (name: string) => name,
): FieldSpec[] {
    return [
        ...(current ? [] : [slugField("name", "Model name", "")]),
        {
            name: "endpoint",
            label: "Target endpoint",
            required: true,
            value: preferred || current?.endpoint || endpoints[0]?.config.name,
            options: endpoints.map((e) => ({
                value: e.config.name,
                label:
                    `${label(e.config.name)} · ${e.config.model_revision}` +
                    (fundingBlock(e) ? " · " + requestLabel(e) : ""),
            })),
        },
        reasonField({
            placeholder:
                "Evaluation passed, release reference, or reason for the change",
        }),
    ];
}

/** The reviewed change: the chosen target and budget, and the version it replaces. */
export function aliasChange(
    endpoints: readonly InferenceEndpoint[],
    values: FieldValues,
    current: InferenceAlias | null,
): AliasDraft {
    const target = endpoints.find((e) => e.config.name === values.endpoint);
    if (!target) throw new Error("Choose a target endpoint.");
    const blocker = fundingBlock(target);
    if (blocker) throw new Error(blocker);
    const body = {
        endpoint: target.config.name,
        endpoint_digest: target.digest,
        budget_digest: target.budget?.digest,
        reason: values.reason,
        ...(current
            ? { expected_digest: current.digest }
            : { name: values.name }),
    };
    return {
        name: current?.name ?? String(values.name),
        action: current ? "promote" : "create",
        body,
        target,
        current,
    };
}

/** Opens the create or switch form. Rereads endpoints first. */
export async function editInferenceAlias(
    studio: Studio,
    current: InferenceAlias | null = null,
    preferred = "",
): Promise<void> {
    const epoch = studio.epoch;
    await refreshInference(studio);
    if (epoch !== studio.epoch) return;
    const endpoints = aliasTargets(studio.endpoints, current);
    if (!endpoints.length) {
        studio.openDetail({
            key: aliasEndpointView,
            title: "Connect an endpoint first",
            label,
            view: aliasEndpointView,
        });
        return;
    }
    studio.closeDetail();
    studio.openForm({
        title: current ? `Switch ${current.name}` : "Create model name",
        description: "Choose the endpoint your application should use.",
        fields: aliasFields(endpoints, current, preferred, modelLabels(studio)),
        submitLabel: "Review target",
        onSubmit: (values) => {
            reviewInferenceAlias(
                studio,
                aliasChange(endpoints, values, current),
            );
        },
    });
}

/** Shows a change for review. Nothing is sent until the person applies it. */
export function reviewInferenceAlias(studio: Studio, draft: AliasDraft) {
    studio.inference.aliasDraft = draft;
    const verb =
        draft.action === "create"
            ? "Create"
            : draft.action === "rollback"
              ? "Restore"
              : "Switch";
    studio.openDetail({
        key: `${aliasReviewView}:${draft.name}`,
        title: `${verb} ${draft.name}`,
        label: "Review routing",
        view: aliasReviewView,
        params: { name: draft.name },
    });
}

/**
 * Applies the reviewed change once. When its outcome is unknown the draft is dropped and
 * the person must read the current version before trying another change; a disconnect
 * meanwhile drops the result.
 */
export async function saveInferenceAlias(studio: Studio): Promise<void> {
    const chat = studio.inference;
    const draft = chat.aliasDraft as AliasDraft | null;
    const epoch = studio.epoch;
    if (!draft || chat.aliasSaving) return;
    chat.aliasSaving = true;
    try {
        const record = await studio.post<InferenceAlias>(
            draft.action === "create"
                ? "/v1/inference/aliases"
                : `${path(draft.name)}/${draft.action}`,
            draft.body,
        );
        if (epoch !== studio.epoch) return;
        chat.aliasDraft = null;
        showInferenceAlias(studio, record);
        refreshInference(studio).catch(() => {});
    } catch (error) {
        if (epoch !== studio.epoch) return;
        chat.aliasDraft = null;
        studio.openDetail({
            key: `${aliasUnconfirmedView}:${draft.name}`,
            title: "Check the model name",
            label: "Change not confirmed",
            view: aliasUnconfirmedView,
            params: { name: draft.name, message: messageOf(error) },
        });
    } finally {
        if (epoch === studio.epoch) chat.aliasSaving = false;
    }
}

/** Opens a name by its exact name, including one beyond the listed pages. */
export function findInferenceAlias(studio: Studio) {
    const epoch = studio.epoch;
    studio.closeDetail();
    studio.openForm({
        title: "Find model name",
        description: "Open a name, including one outside the current page.",
        fields: [slugField("name", "Model name")],
        submitLabel: "Open",
        onSubmit: async (values) => {
            const record = await studio.api<InferenceAlias>(
                path(String(values.name)),
            );
            if (epoch === studio.epoch) showInferenceAlias(studio, record);
        },
    });
}

/** Opens a model name's versions. */
export function openAliasHistory(studio: Studio, name: string) {
    studio.openDetail({
        key: `${aliasHistoryView}:${name}`,
        title: `${name} history`,
        label: "Model versions",
        view: aliasHistoryView,
        params: { name },
    });
}

/** Reads a model name and its versions from `after`. */
export async function readAliasHistory(
    studio: Studio,
    name: string,
    after: number | string = 0,
) {
    const [current, history] = await Promise.all([
        studio.api<InferenceAlias>(path(name)),
        studio.api<{ items: AliasVersion[]; next_cursor?: number | null }>(
            `${path(name)}/events?after=${encodeURIComponent(String(after))}`,
        ),
    ]);
    return { current, history };
}

/**
 * Offers to restore the target of an older version. Rejects when that target or its
 * budget has changed since.
 */
export async function restoreInferenceAlias(
    studio: Studio,
    current: InferenceAlias,
    old: AliasVersion,
): Promise<void> {
    const epoch = studio.epoch;
    const target = await studio.api<InferenceEndpoint>(
        `/v1/inference/endpoints/${encodeURIComponent(old.endpoint)}`,
    );
    if (epoch !== studio.epoch) return;
    if (
        target.digest !== old.endpoint_digest ||
        target.budget?.digest !== old.budget_digest
    )
        throw new Error(
            "The old target or budget changed. Open the current version.",
        );
    studio.closeDetail();
    studio.openForm({
        title: `Restore ${current.name}`,
        description: `Use the target from version ${old.revision}.`,
        fields: [reasonField()],
        submitLabel: "Review target",
        onSubmit: (values) => {
            reviewInferenceAlias(studio, {
                name: current.name,
                action: "rollback",
                current,
                target,
                body: {
                    expected_digest: current.digest,
                    to_revision: old.revision,
                    reason: values.reason,
                },
            });
        },
    });
}

/** Asks for a reason, then pauses or resumes the name. A failed write is not retried. */
export function toggleInferenceAlias(studio: Studio, current: InferenceAlias) {
    const epoch = studio.epoch;
    const verb = current.enabled ? "Pause" : "Resume";
    studio.closeDetail();
    studio.openForm({
        title: `${verb} ${current.name}`,
        description:
            "Existing requests may still finish. Other model names are unchanged.",
        fields: [reasonField()],
        submitLabel: `${verb} name`,
        onSubmit: async (values) => {
            let result: InferenceAlias;
            try {
                result = await studio.post<InferenceAlias>(
                    `${path(current.name)}/state`,
                    {
                        expected_digest: current.digest,
                        enabled: !current.enabled,
                        reason: values.reason,
                    },
                );
            } catch (error) {
                throw new Error(
                    `${messageOf(error)} Reopen the model name before retrying.`,
                    { cause: error },
                );
            }
            if (epoch !== studio.epoch) return;
            showInferenceAlias(studio, result);
            refreshInference(studio).catch(() => {});
        },
    });
}

/**
 * Opens the name in the playground after reading it again. A name that cannot take
 * requests stays open with its reason. Sends no inference request.
 */
export async function useInferenceAlias(
    studio: Studio,
    name: string,
): Promise<void> {
    if (studio.inference.pending)
        throw new Error("Finish the current inference request first.");
    const epoch = studio.epoch;
    await refreshInference(studio);
    if (epoch !== studio.epoch) return;
    // The name may be beyond the first listing page, so it is read on its own.
    const record = await studio.api<InferenceAlias>(path(name));
    if (epoch !== studio.epoch) return;
    studio.inferenceAliases = {
        ...studio.inferenceAliases,
        items: [
            ...studio.inferenceAliases.items.filter(
                (a) => a.name !== record.name,
            ),
            record,
        ],
    };
    studio.inference.aliasRecord = record;
    if (record.blocker) return;
    studio.closeDetail();
    resetInferenceConversation(studio, record.name);
    await goto(resolve("/(app)/inference"));
}
