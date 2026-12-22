import { confirmation, slugField, type FieldSpec } from "#lib/forms/index.ts";
import { budgetConfirmation, createAllowance } from "./confirmation.svelte.ts";
import { budgetMoney, short } from "#lib/format/index.ts";
import { refreshBudgetCatalog } from "#lib/features/training/managed.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { openInferenceBudget } from "../open.ts";
import { refreshInference } from "../state.ts";
import type { InferenceBudget, InferenceEndpoint } from "../types.ts";
import {
    budgetPath,
    openChargeResult,
    recoveryKey,
    requestPath,
} from "./budgets.ts";
import type { ChargeRecord, RecoveryPreview } from "./types.ts";

const amount = "[0-9]+(\\.[0-9]{1,6})?";

// A failed refresh after a saved write must not reopen the form for another submission.
const refreshAfterWrite = (studio: Studio) =>
    refreshInference(studio).catch(() => {});

async function refreshAllowance(studio: Studio, name: string, epoch: number) {
    const current = () => studio.epoch === epoch && studio.connected;
    await refreshAfterWrite(studio);
    if (current() && studio.managed.catalog?.customer_budget?.name === name) {
        try {
            await refreshBudgetCatalog(studio);
        } catch {
            if (current())
                studio.notify("Refresh to check the available requests.", true);
        }
    }
    return current();
}

const message = (error: unknown) =>
    error instanceof Error ? error.message : String(error);

/** The fields of "Create an inference budget". */
export function budgetFields(): FieldSpec[] {
    return [
        slugField("name", "Budget name", "pilot-inference"),
        slugField("project", "Project", "pilot"),
        {
            name: "max_usd",
            label: "Total allowance (USD)",
            required: true,
            value: "10.00",
            pattern: amount,
            maxLength: 20,
            hint: "Holds plus recorded charges must fit before a new request starts. The allowance cannot be edited or reset.",
        },
        {
            name: "reserve_per_request_usd",
            label: "Hold per request (USD)",
            required: true,
            value: "0.10",
            pattern: amount,
            maxLength: 20,
            hint: "Choose a conservative amount covering the endpoint’s maximum input, output and provider charges. This is your reserve, not a price estimate.",
        },
        {
            name: "max_concurrency",
            label: "Requests in flight",
            type: "number",
            min: 1,
            max: 128,
            value: 4,
            required: true,
            hint: "Shared across all endpoints using this budget.",
        },
        {
            name: "approval_ref",
            label: "Budget review reference",
            required: true,
            maxLength: 500,
            placeholder: "Internal approval or ticket",
            hint: "A reference only. Do not enter credentials, payment details or raw bills.",
        },
    ];
}

/** Opens "Create an inference budget". Saving opens the new budget's review. */
export function openCreateBudget(studio: Studio): boolean {
    if (
        !studio.requireConnection() ||
        studio.workspace?.workspace_role === "viewer"
    )
        return false;
    const epoch = studio.epoch;
    studio.closeDetail();
    return studio.openForm({
        title: "Create an inference budget",
        description:
            "Share this lifetime allowance across the endpoints you attach. Saving starts no jobs or payments.",
        ...budgetConfirmation(
            studio,
            budgetFields(),
            "Create budget",
            (values) => createAllowance(studio, values),
            async (budget, result) => {
                if (
                    !(await refreshAllowance(studio, budget.config.name, epoch))
                )
                    return;
                if (result === "different")
                    studio.notify(
                        "The saved budget has different settings. Review the existing budget.",
                        true,
                    );
                else if (result === "verified")
                    studio.notify("Verified the saved inference budget.");
                openInferenceBudget(studio, budget.config.name);
            },
        ),
    });
}

/**
 * Opens "Attach budget" for `endpoint`, after reading the budget's current amounts. The
 * binding cannot be changed later.
 */
export async function openAttachBudget(
    studio: Studio,
    name: string,
    endpoint: string,
): Promise<boolean> {
    if (
        !studio.requireConnection() ||
        studio.workspace?.workspace_role === "viewer"
    )
        return false;
    const epoch = studio.epoch;
    const budget = await studio.api<InferenceBudget>(budgetPath(name));
    if (
        epoch !== studio.epoch ||
        !studio.connected ||
        budget?.config?.name !== name
    )
        return false;
    const path = `/v1/inference/endpoints/${encodeURIComponent(endpoint)}`;
    const binding = (target: InferenceEndpoint) =>
        target?.config?.name === endpoint ? (target.budget ?? null) : null;
    studio.closeDetail();
    return studio.openForm({
        title: "Attach budget",
        description: `Attach ${endpoint} to ${name}. ${budgetMoney(budget.available_usd)} available, ${budgetMoney(budget.config.reserve_per_request_usd)} held per request. This cannot be changed later. Previous requests are not included.`,
        ...budgetConfirmation(
            studio,
            [
                confirmation(
                    "I reviewed the allowance and per-request hold for this endpoint.",
                ),
            ],
            "Attach budget",
            () => ({
                name,
                send: async () =>
                    binding(
                        await studio.post<InferenceEndpoint>(path + "/budget", {
                            budget: name,
                        }),
                    ),
                readEndpointBudget: async () =>
                    binding(await studio.api<InferenceEndpoint>(path)),
                matches: (current) =>
                    current.config.project === budget.config.project &&
                    current.digest === budget.digest,
            }),
            async (_, result) => {
                await refreshAfterWrite(studio);
                if (epoch !== studio.epoch || !studio.connected) return;
                if (result === "different") {
                    studio.notify(
                        "The endpoint has a different allowance. Review it before sending a request.",
                        true,
                    );
                    return;
                }
                studio.notify(
                    result === "verified"
                        ? "Verified the endpoint’s budget. No request has been sent."
                        : "Budget attached. No request has been sent.",
                );
            },
        ),
    });
}

/** Opens "Pause budget" or "Resume budget", which needs a reason. Then reopens the budget. */
export function openBudgetState(
    studio: Studio,
    name: string,
    enabled: boolean,
    runId = "",
): boolean {
    if (
        !studio.requireConnection() ||
        studio.workspace?.workspace_role === "viewer"
    )
        return false;
    const epoch = studio.epoch;
    const title = enabled ? "Resume budget" : "Pause budget";
    studio.closeDetail();
    return studio.openForm({
        title,
        description: enabled
            ? "New requests can use the remaining allowance. Existing holds and charges stay in place."
            : "Pausing blocks new requests. Reserved requests may still finish. Compute keeps running and may still incur charges. Review each session separately.",
        ...budgetConfirmation(
            studio,
            [
                {
                    name: "reason",
                    label: "Review reference or reason",
                    required: true,
                    maxLength: 500,
                },
            ],
            title,
            (values) => ({
                name,
                send: () =>
                    studio.post<InferenceBudget>(`${budgetPath(name)}/state`, {
                        ...values,
                        enabled,
                    }),
                matches: (budget) => budget.enabled === enabled,
            }),
            async (budget, result) => {
                if (
                    !(await refreshAllowance(studio, budget.config.name, epoch))
                )
                    return;
                if (result !== "saved")
                    studio.notify(
                        budget.enabled
                            ? "Budget is currently active."
                            : "Budget is currently paused.",
                        result === "different",
                    );
                openInferenceBudget(studio, name, runId);
            },
        ),
    });
}

/**
 * Opens "Mark outcome unknown" for the request a recovery check allowed it for. Opens
 * nothing unless that check is still open in this connection and allowed it. The write is
 * sent at most once: after an unconfirmed response, it shows "Check the saved request"
 * and never retries.
 */
export function openMarkUnknown(
    studio: Studio,
    view: {
        id: string;
        runId: string;
        epoch: number;
        preview: RecoveryPreview;
    },
): boolean {
    const { id, runId, epoch, preview } = view;
    if (
        !preview.can_acknowledge ||
        epoch !== studio.epoch ||
        studio.detail?.key !== recoveryKey(id)
    )
        return false;
    let submitted = false;
    const current = () => epoch === studio.epoch && studio.connected;
    studio.closeDetail();
    return studio.openForm({
        title: "Mark outcome unknown",
        description:
            "Confirm the original runner has stopped. Funds remain held; billing review is a separate step.",
        fields: [
            {
                name: "evidence_ref",
                label: "How did you check?",
                required: true,
                maxLength: 500,
                hint: "Reference the process, restart or incident you checked. Do not paste keys, prompts or customer data.",
            },
            {
                name: "runner_stopped",
                label: "I checked that the original runner has stopped. I understand the provider outcome and charges may still be unknown.",
                type: "checkbox",
                required: true,
            },
        ],
        submitLabel: "Mark unknown · keep funds held",
        onSubmit: async (values) => {
            if (!current())
                throw new Error("Reconnect and review the request again.");
            if (submitted)
                throw new Error(
                    "Check the saved request before reviewing again.",
                );
            submitted = true;
            let result: ChargeRecord;
            try {
                result = await studio.post<ChargeRecord>(
                    `${requestPath(id)}/acknowledge-unknown`,
                    { ...values, expected_digest: preview.expected_digest },
                );
            } catch (error) {
                if (!current()) return;
                openChargeResult(studio, id, runId, {
                    outcome: "unconfirmed",
                    error: message(error),
                });
                return;
            }
            if (!current()) return;
            openChargeResult(studio, id, runId, {
                outcome: "unknown",
                record: result,
            });
            void refreshAfterWrite(studio);
        },
    });
}

/**
 * Opens "Reconcile request charge" after reading the request. Recording sends the
 * reservation revision that was read, so a charge recorded meanwhile is rejected rather
 * than overwritten. Throws for a pending request or one without accounting.
 */
export async function openReconcileCharge(
    studio: Studio,
    id: string,
    runId = "",
): Promise<boolean> {
    if (!studio.requireConnection()) return false;
    const epoch = studio.epoch;
    const record = await studio.api<ChargeRecord>(requestPath(id));
    if (epoch !== studio.epoch || !studio.connected) return false;
    const budget = record.budget;
    if (!budget || record.status === "pending")
        throw new Error("This request cannot be reconciled yet.");
    studio.closeDetail();
    return studio.openForm({
        title: "Reconcile request charge",
        description: `Request ${short(id)} holds ${budgetMoney(budget.held_usd)}. Recording a charge replaces this hold and may release funds for new requests.`,
        fields: [
            {
                name: "charge_usd",
                label: "Confirmed charge (USD)",
                required: true,
                value: budget.recorded_charge_usd || "",
                pattern: amount,
                maxLength: 20,
                hint: "Zero requires evidence of no charge. Do not copy a token estimate.",
            },
            {
                name: "evidence_ref",
                label: "Reconciliation evidence reference",
                required: true,
                maxLength: 500,
                hint: "A billing line or internal review reference. No credentials or raw bills.",
            },
            confirmation(
                "I checked the charge and understand that this updates available funds.",
            ),
        ],
        submitLabel: "Record charge",
        onSubmit: async (values) => {
            const result = await studio.post<ChargeRecord>(
                `${requestPath(id)}/charge`,
                {
                    charge_usd: values.charge_usd,
                    evidence_ref: values.evidence_ref,
                    expected_revision: budget.revision,
                },
            );
            await refreshAfterWrite(studio);
            if (epoch !== studio.epoch || !studio.connected) return;
            openChargeResult(studio, id, runId, {
                outcome: "recorded",
                record: result,
            });
        },
    });
}
