import { confirmation, slugField, type FieldSpec } from "#lib/forms/index.ts";
import { budgetMoney, short } from "#lib/format/index.ts";
import { refreshBudgetCatalog } from "#lib/features/training/managed.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { openInferenceBudget } from "../open.ts";
import { refreshInference } from "../state.ts";
import type { InferenceBudget } from "../types.ts";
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
    if (!studio.requireConnection()) return false;
    studio.closeDetail();
    return studio.openForm({
        title: "Create an inference budget",
        description:
            "A local lifetime allowance, shared by the endpoints you attach. No money is transferred and no cloud resources are created.",
        fields: budgetFields(),
        submitLabel: "Create budget",
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            const budget = await studio.post<InferenceBudget>(
                "/v1/inference/budgets",
                values,
            );
            await refreshAfterWrite(studio);
            if (epoch !== studio.epoch || !studio.connected) return;
            openInferenceBudget(studio, budget.config.name);
        },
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
    if (!studio.requireConnection()) return false;
    const epoch = studio.epoch;
    const budget = await studio.api<InferenceBudget>(budgetPath(name));
    if (epoch !== studio.epoch || !studio.connected) return false;
    studio.closeDetail();
    return studio.openForm({
        title: "Attach budget",
        description: `Attach ${endpoint} to ${name}: ${budgetMoney(budget.available_usd)} available, ${budgetMoney(budget.config.reserve_per_request_usd)} held per request. This cannot be changed later. Previous requests are not included.`,
        fields: [
            confirmation(
                "I reviewed the allowance and per-request hold for this endpoint.",
            ),
        ],
        submitLabel: "Attach budget",
        onSubmit: async () => {
            await studio.post(
                `/v1/inference/endpoints/${encodeURIComponent(endpoint)}/budget`,
                { budget: name },
            );
            await refreshAfterWrite(studio);
            if (epoch !== studio.epoch || !studio.connected) return;
            studio.notify("Budget attached. No request has been sent.");
        },
    });
}

/** Opens "Pause budget" or "Resume budget", which needs a reason. Then reopens the budget. */
export function openBudgetState(
    studio: Studio,
    name: string,
    enabled: boolean,
    runId = "",
): boolean {
    if (!studio.requireConnection()) return false;
    const title = enabled ? "Resume budget" : "Pause budget";
    studio.closeDetail();
    return studio.openForm({
        title,
        description:
            "Existing holds and charges stay in place. Reserved requests may still finish and incur charges.",
        fields: [
            {
                name: "reason",
                label: "Review reference or reason",
                required: true,
                maxLength: 500,
            },
        ],
        submitLabel: title,
        onSubmit: async (values) => {
            const epoch = studio.epoch;
            await studio.post(`${budgetPath(name)}/state`, {
                ...values,
                enabled,
            });
            await refreshAfterWrite(studio);
            if (epoch !== studio.epoch || !studio.connected) return;
            if (studio.managed.catalog?.customer_budget?.name === name) {
                await refreshBudgetCatalog(studio).catch(() => {
                    if (epoch === studio.epoch && studio.connected)
                        studio.notify(
                            "Budget saved. Refresh to check the available requests.",
                            true,
                        );
                });
                if (epoch !== studio.epoch || !studio.connected) return;
            }
            openInferenceBudget(studio, name, runId);
        },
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
