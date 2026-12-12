import type { Studio } from "#lib/state/studio.svelte.ts";
import { refreshTraceData } from "../data.ts";
import type { IssuedTraceCredential, TraceCredential } from "../types.ts";
import {
    credentialFieldUpdate,
    credentialFields,
    credentialRequest,
    replacementFields,
    replacementRequest,
} from "./logic.ts";

/** Detail views of application credentials. Each takes `{ id }`; keys are "<view>:<id>". */
export const credentialView = "trace-credential";
export const issuedCredentialView = "trace-credential-issued";
export const connectionView = "trace-connection";

const label = "Application access";

let issued: { epoch: number; credential: IssuedTraceCredential } | null = null;

/**
 * Hands a just-issued credential's secret to the view that shows it, once. The secret
 * never enters Studio state, detail params, storage or the URL; a view that mounts later
 * finds nothing and offers a replacement instead.
 */
export function takeIssuedCredential(
    studio: Studio,
    id: string,
): IssuedTraceCredential | null {
    const held = issued;
    if (!held || held.credential.id !== id) return null;
    issued = null;
    return held.epoch === studio.epoch ? held.credential : null;
}

/** The credential record without its secret. */
export function withoutSecret({
    token,
    ...record
}: IssuedTraceCredential): TraceCredential {
    void token;
    return record;
}

/** Shows a credential's one-time secret with its connection steps. */
export function showIssuedCredential(
    studio: Studio,
    credential: IssuedTraceCredential,
): void {
    const record = withoutSecret(credential);
    issued = { epoch: studio.epoch, credential };
    studio.selected = { type: "trace-credential", id: record.id, record };
    studio.openDetail({
        key: `${issuedCredentialView}:${record.id}`,
        title: "Save your application credential",
        label,
        view: issuedCredentialView,
        params: { id: record.id },
    });
}

export function openTraceCredential(
    studio: Studio,
    record: Pick<TraceCredential, "id"> & { name?: string },
): void {
    studio.openDetail({
        key: `${credentialView}:${record.id}`,
        title: record.name || record.id,
        label,
        view: credentialView,
        params: { id: record.id },
    });
}

/** Shows how a service checks its route, credential and policy before sending traces. */
export function openTraceConnection(
    studio: Studio,
    record: Pick<TraceCredential, "id">,
): void {
    studio.openDetail({
        key: `${connectionView}:${record.id}`,
        title: "Check from your service",
        label: "Application connection",
        view: connectionView,
        params: { id: record.id },
    });
}

function afterIssuing(
    studio: Studio,
    epoch: number,
    credential: IssuedTraceCredential,
    failed: string,
): void {
    if (studio.epoch !== epoch) return;
    // The one-time secret is shown even when the separate list refresh fails.
    showIssuedCredential(studio, credential);
    const current = () => studio.epoch === epoch;
    refreshTraceData(studio, { current }).catch(() => {
        if (current()) studio.notify(failed, true);
    });
}

/** Opens the form that issues a new application credential. */
export function newTraceCredential(studio: Studio): void {
    const requestId = crypto.randomUUID();
    const epoch = studio.epoch;
    studio.openForm({
        title: "Connect an application",
        description:
            "Choose what this service may send. The credential cannot access other workflows or read stored data.",
        fields: credentialFields(studio.session?.email ?? ""),
        update: credentialFieldUpdate,
        kind: "trace-credential",
        submitLabel: "Create credential",
        onSubmit: async (values) => {
            const credential = await studio.post<IssuedTraceCredential>(
                "/v1/trace-credentials",
                credentialRequest(
                    values,
                    studio.workspace?.tenant ?? "",
                    requestId,
                ),
            );
            afterIssuing(
                studio,
                epoch,
                credential,
                "Credential created. Refresh the list to see its status.",
            );
        },
    });
}

/** Opens the form that issues a credential with `record`'s policy and limits. */
export function replaceTraceCredential(
    studio: Studio,
    record: TraceCredential,
): void {
    const requestId = crypto.randomUUID();
    const epoch = studio.epoch;
    studio.openForm({
        title: "Create replacement credential",
        description:
            "Keep the same approved capture policy. Update and test your service with the new secret, then revoke the old credential.",
        fields: replacementFields(record),
        kind: "trace-credential",
        submitLabel: "Create replacement",
        onSubmit: async (values) => {
            const credential = await studio.post<IssuedTraceCredential>(
                "/v1/trace-credentials",
                replacementRequest(record, values, requestId),
            );
            afterIssuing(
                studio,
                epoch,
                credential,
                "Replacement created. Refresh the list to see its status.",
            );
        },
    });
}

/** Asks before revoking `record`, then refreshes the list and calls `reload`. */
export function revokeTraceCredential(
    studio: Studio,
    record: TraceCredential,
    reload: () => Promise<void>,
): void {
    const epoch = studio.epoch;
    studio.openForm({
        title: "Revoke application credential",
        description: `Stop ${record.name} from submitting new traces. In-flight captures that committed first and existing stored records remain.`,
        fields: [],
        submitLabel: "Revoke credential",
        danger: true,
        onSubmit: async () => {
            await studio.post(
                `/v1/trace-credentials/${encodeURIComponent(record.id)}/revoke`,
            );
            const current = () => studio.epoch === epoch;
            if (!current()) return;
            await refreshTraceData(studio, { current });
            if (!current()) return;
            await reload();
            studio.notify("Credential revoked.");
        },
    });
}
