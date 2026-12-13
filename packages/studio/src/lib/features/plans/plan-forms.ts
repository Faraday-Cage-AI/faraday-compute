import { confirmation } from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import type { Plan } from "./types.ts";

/** Reloads the plan's detail view after a form changed the plan. */
export type ReopenPlan = () => Promise<void> | void;

/** Opens the review dialog that approves the plan's exact digest. */
export function approvePlan(
    studio: Studio,
    plan: Plan,
    reopen: ReopenPlan,
): boolean {
    return studio.openForm({
        title: "Approve plan",
        description: `${plan.spec.name} · ${plan.namespace} · context: ${plan.target_context || "not configured"}`,
        fields: [
            {
                name: "digest",
                label: "Plan digest",
                value: plan.digest,
                readonly: true,
                required: true,
            },
            confirmation(
                "I reviewed this plan's configuration, manifest and cluster target.",
            ),
        ],
        submitLabel: "Approve plan",
        async onSubmit(values) {
            await studio.post(
                `/v1/plans/${encodeURIComponent(plan.id)}/approve`,
                { digest: values.digest },
            );
            await studio.refresh();
            await reopen();
            studio.notify("Plan approved. No workload was submitted.");
        },
    });
}

/**
 * Opens the dialog that submits the plan to its cluster or, with `remove`, deletes its
 * namespace. Either needs the plan name or namespace typed out. Throws when cluster
 * writes are disabled.
 */
export function mutatePlan(
    studio: Studio,
    plan: Plan,
    remove: boolean,
    reopen: ReopenPlan,
): boolean {
    if (!studio.workspace?.apply_enabled)
        throw new Error("Cluster writes are disabled on this instance.");
    const expected = remove ? plan.namespace : plan.spec.name;
    const path = `/v1/plans/${encodeURIComponent(plan.id)}`;
    return studio.openForm({
        title: remove ? "Delete namespace" : "Submit to cluster",
        description: remove
            ? `This deletes namespace ${plan.namespace}, including its PVCs and Secrets, in ${plan.target_context}. Storage may be lost.`
            : `Submit ${plan.spec.name} to ${plan.target_context}, namespace ${plan.namespace}. This can start a paid workload.`,
        fields: [
            {
                name: "target",
                label: `Type ${expected} to confirm`,
                required: true,
            },
            confirmation(
                remove
                    ? "I reviewed the namespace and storage to be deleted."
                    : "I approve starting this workload on the displayed cluster.",
            ),
        ],
        submitLabel: remove ? "Delete namespace" : "Submit workload",
        danger: remove,
        async onSubmit(values) {
            if (values.target !== expected)
                throw new Error(
                    "The confirmation does not match the displayed target.",
                );
            if (remove) await studio.api(path, { method: "DELETE" });
            else await studio.post(`${path}/apply`);
            await studio.refresh();
            await reopen();
            studio.notify(
                remove
                    ? "Deletion requested. Check live status to confirm completion."
                    : "Workload submitted. Check live status for readiness.",
            );
        },
    });
}

/**
 * Opens the form that downloads the namespace, isolation and storage resources the plan
 * needs, for a compute setup saved for the plan's cluster context. Says so in an error
 * notice when there is none.
 */
export function preparePlan(studio: Studio, plan: Plan): boolean {
    const profiles = studio.profiles.filter(
        (p) => p.content.context === plan.target_context,
    );
    if (!profiles.length) {
        studio.notify(
            "Add a compute setup for this plan's cluster context first.",
            true,
        );
        return false;
    }
    return studio.openForm({
        title: "Prepare private storage",
        description:
            "Download namespace, isolation and storage resources for review. Input volumes must be populated before submission.",
        fields: [
            {
                name: "profile_id",
                label: "Compute setup",
                required: true,
                options: profiles.map((p) => ({
                    value: p.id,
                    label: p.content.name,
                })),
            },
        ],
        submitLabel: "Download preparation",
        async onSubmit(values) {
            const result = await studio.api<{ resources: unknown[] }>(
                `/v1/plans/${encodeURIComponent(plan.id)}/preparation?profile_id=${encodeURIComponent(String(values.profile_id))}`,
            );
            studio.saveJson(
                { apiVersion: "v1", kind: "List", items: result.resources },
                `${plan.id}-preparation.json`,
            );
            studio.notify(
                "Preparation downloaded. No cluster resources changed.",
            );
        },
    });
}
