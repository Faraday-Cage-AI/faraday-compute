import { ApiError } from "#lib/api/errors.ts";
import { managedMicros } from "#lib/features/training/managed.ts";
import type { FieldSpec, FieldValues } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { FormRequest } from "#lib/state/types.ts";
import type { InferenceBudget } from "../types.ts";
import { budgetPath } from "./budgets.ts";

type Change = {
    name: string;
    send: () => Promise<InferenceBudget | null>;
    // A permanent binding must be checked on the endpoint itself.
    readEndpointBudget?: () => Promise<InferenceBudget | null>;
    matches: (budget: InferenceBudget) => boolean;
};

function sameAmount(a: unknown, b: unknown) {
    const valid = (v: unknown): v is number | string =>
        (typeof v === "number" || typeof v === "string") &&
        /^\d{1,20}(\.\d{1,6})?$/.test(String(v));
    return valid(a) && valid(b) && managedMicros(a) === managedMicros(b);
}

export function createAllowance(
    studio: Studio,
    values: FieldValues,
    binding?: { name: string; project: string; pin: string },
): Change {
    const body = binding
        ? { ...values, name: binding.name, project: binding.project }
        : values;
    const name = String(body.name).trim();
    return {
        name,
        send: () =>
            binding
                ? studio.api<InferenceBudget>(
                      "/v1/managed-runs/inference-budget",
                      {
                          method: "POST",
                          headers: { "X-Faraday-Profile-SHA256": binding.pin },
                          body: JSON.stringify(body),
                      },
                  )
                : studio.post<InferenceBudget>("/v1/inference/budgets", body),
        matches: ({ config }) =>
            config.project === String(body.project).trim() &&
            config.approval_ref === String(values.approval_ref).trim() &&
            config.max_concurrency === values.max_concurrency &&
            sameAmount(config.max_usd, values.max_usd) &&
            sameAmount(
                config.reserve_per_request_usd,
                values.reserve_per_request_usd,
            ),
    };
}

// Keep the reviewed values in memory only. After a lost reply the form can
// check the original record again, but can never replay the write.
export function budgetConfirmation(
    studio: Studio,
    fields: readonly FieldSpec[],
    label: string,
    review: (values: FieldValues) => Change,
    complete: (
        budget: InferenceBudget,
        result: "saved" | "verified" | "different",
    ) => Promise<void>,
    sameProfile: () => boolean = () => true,
): Pick<FormRequest, "fields" | "submitLabel" | "update" | "onSubmit"> {
    const { epoch, workspaceId } = studio;
    const current = () =>
        studio.connected &&
        studio.epoch === epoch &&
        studio.workspaceId === workspaceId &&
        studio.workspace?.workspace_role !== "viewer" &&
        sameProfile();
    let pending = $state.raw<Change | null>(null);
    const locked = Object.fromEntries(
        fields.map((f) => [f.name, { disabled: true }]),
    );
    const checkMessage =
        "Couldn’t confirm the budget. Check status again. This won’t resend the change.";
    const changed =
        "The connection changed. Refresh and review the budget again.";
    return {
        fields,
        submitLabel: () => (pending ? "Check status" : label),
        update: () => (pending ? locked : {}),
        onSubmit: async (values) => {
            if (!current()) throw new Error(changed);
            const change = pending ?? review(values);
            const valid = (b: InferenceBudget | null) =>
                b?.config?.name === change.name &&
                typeof b.enabled === "boolean";
            if (!pending) {
                let saved: InferenceBudget | null = null;
                try {
                    saved = await change.send();
                } catch (error) {
                    // Auth, validation, conflict and explicit non-acceptance
                    // are definitive. Keep the original field errors.
                    if (
                        !(error instanceof ApiError) ||
                        error.notAccepted ||
                        (error.status !== undefined &&
                            error.status < 500 &&
                            error.status !== 408)
                    )
                        throw error;
                }
                if (!current()) throw new Error(changed);
                pending = change;
                if (saved && valid(saved) && change.matches(saved)) {
                    await complete(saved, "saved");
                    return;
                }
            }
            let existing: InferenceBudget | null;
            try {
                existing = change.readEndpointBudget
                    ? await change.readEndpointBudget()
                    : await studio.api<InferenceBudget>(
                          budgetPath(change.name),
                      );
            } catch (error) {
                if (!current()) throw new Error(changed, { cause: error });
                if (error instanceof ApiError && error.status === 404)
                    throw new Error(
                        "No record is visible yet. Check status again or cancel to review the original request.",
                        { cause: error },
                    );
                throw new Error(checkMessage, { cause: error });
            }
            if (!current()) throw new Error(changed);
            // The correct endpoint may already be permanently bound to
            // another allowance. A budget lookup itself must match by name.
            if (
                !existing?.config?.name ||
                typeof existing.enabled !== "boolean" ||
                (!change.readEndpointBudget && !valid(existing))
            )
                throw new Error(checkMessage);
            await complete(
                existing,
                valid(existing) && change.matches(existing)
                    ? "verified"
                    : "different",
            );
        },
    };
}
