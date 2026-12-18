import { modelLabels } from "../model-labels.ts";
import { inferenceClientExamples } from "#lib/codegen/inference-client.js";
import {
    slugField,
    type FieldSpec,
    type FieldValues,
} from "#lib/forms/index.ts";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { openInferenceApplications } from "../open.ts";
import { selectedInferenceEndpoint } from "../selection.ts";
import type { InferenceEndpoint } from "../types.ts";
import type {
    GrantPreview,
    InferenceGrant,
    IssuedInferenceGrant,
    ModelGrant,
} from "./types.ts";

/** Detail views of application access besides the shared `inference-applications`. */
export const applicationView = "inference-application";
export const issuedView = "inference-access-issued";
export const reviewView = "inference-access-review";
export const prepareView = "inference-access-prepare";

const label = "Inference access";

/**
 * The origin generated examples call. A field so tests can stand in an HTTPS origin.
 */
export const exampleOrigin = { current: (): string => location.origin };

/** Endpoints access can be granted to: enabled, with a budget that can dispatch now. */
export const grantableEndpoints = (endpoints: readonly InferenceEndpoint[]) =>
    endpoints.filter((e) => e.enabled && e.budget?.can_dispatch);

/** The models a grant pins: each endpoint with the digests of its setup and budget. */
export function grantModels(
    endpoints: readonly InferenceEndpoint[],
): ModelGrant[] {
    return endpoints.map((e) => ({
        endpoint: e.config.name,
        digest: e.digest,
        budget_digest: e.budget?.digest,
    }));
}

/** Whether access can still be revoked. */
export const revocable = (record: Pick<InferenceGrant, "status">) =>
    record.status === "active" || record.status === "exhausted";

const limits: [string, string, number, number][] = [
    ["max_requests", "Maximum requests", 20, 10000],
    ["requests_per_minute", "Requests per minute", 10, 1000],
    ["max_concurrency", "Requests in flight", 1, 32],
    ["max_input_chars", "Input character limit", 16000, 128000],
    ["max_output_tokens", "Output token limit", 512, 8192],
];

/**
 * The access form. `previous` prefills a replacement; `preferred` is the playground's
 * endpoint, selected by default.
 */
export function grantFields(
    endpoints: readonly InferenceEndpoint[],
    {
        previous = null,
        member = false,
        preferred,
    }: {
        previous?: InferenceGrant | null;
        member?: boolean;
        preferred?: InferenceEndpoint;
    } = {},
    label = (name: string) => name,
): FieldSpec[] {
    const projects = [
        ...new Set(endpoints.map((e) => e.budget!.config.project)),
    ];
    const selected =
        previous?.models.map((m) => m.endpoint) ??
        (preferred ? [preferred.config.name] : []);
    return [
        ...(member
            ? [
                  {
                      name: "member_email",
                      label: "Company sign-in email",
                      required: true,
                      maxLength: 254,
                      hint: "This person must already be allowed through Cloudflare Access.",
                  } satisfies FieldSpec,
              ]
            : []),
        slugField(
            "name",
            member ? "Access name" : "Application name",
            previous?.name ?? "",
        ),
        {
            name: "project",
            label: "Project",
            options: projects,
            value:
                previous?.project ??
                preferred?.budget?.config.project ??
                projects[0],
            required: true,
        },
        {
            name: "models",
            label: "Approved models",
            type: "choices",
            options: endpoints.map((e) => ({
                value: e.config.name,
                label: `${label(e.config.name)} · ${e.budget!.config.project}`,
            })),
            value: selected,
            required: true,
        },
        {
            name: "max_usd",
            label: "Allowance (USD)",
            value: previous?.max_usd ?? "",
            required: true,
            pattern: "[0-9]+(\\.[0-9]{1,6})?",
            hint: "Holds and recorded charges count toward this allowance and the shared budget. This is not a provider billing cap.",
        },
        {
            name: "approval_ref",
            label: "Data and spending approval",
            value: previous?.approval_ref ?? "",
            required: true,
            maxLength: 500,
            placeholder: "Approved service, data and model use",
        },
        {
            name: "expires_in_hours",
            label: "Expires after (hours)",
            type: "number",
            value: 24,
            min: 1,
            max: 720,
            required: true,
        },
        ...limits.map(([name, text, value, max]): FieldSpec => ({
            name,
            label: text,
            type: "number",
            value: (previous?.[name] as number | undefined) ?? value,
            min: 1,
            max,
            required: true,
            advanced: true,
        })),
    ];
}

/**
 * The reviewed grant: the request body with each chosen model pinned to its endpoint and
 * budget digests. `requestId` stays the same for one form opening, so a repeated
 * submission cannot create a second grant.
 */
export function grantPreview(
    endpoints: readonly InferenceEndpoint[],
    values: FieldValues,
    requestId: string,
    member = false,
): GrantPreview {
    const names = (values.models as string[] | undefined) ?? [];
    const chosen = endpoints.filter((e) => names.includes(e.config.name));
    if (!chosen.length || chosen.length > 8)
        throw new Error("Choose between one and eight models.");
    if (chosen.some((e) => e.budget?.config.project !== values.project))
        throw new Error(
            "Choose models whose shared budget belongs to this project.",
        );
    return {
        type: "inference-access-preview",
        body: { ...values, request_id: requestId, models: grantModels(chosen) },
        endpoints: chosen,
        member,
    };
}

/** Opens the form that grants an application, or a teammate, access to models. */
export function newInferenceApplication(
    studio: Studio,
    previous: InferenceGrant | null = null,
    member = false,
): void {
    const endpoints = grantableEndpoints(studio.endpoints);
    if (!endpoints.length) {
        studio.openDetail({
            key: prepareView,
            title: "Prepare a model first",
            label: "Application access",
            view: prepareView,
        });
        return;
    }
    const preferred = selectedInferenceEndpoint(studio, studio.inference.model);
    const requestId = crypto.randomUUID();
    studio.openForm({
        title: member ? "Add teammate" : "Connect an application",
        description:
            "Choose models and limits. Review the destinations and recording policy before creating access.",
        fields: grantFields(
            endpoints,
            { previous, member, preferred },
            modelLabels(studio),
        ),
        submitLabel: "Review access",
        onSubmit: (values) => {
            studio.selected = grantPreview(
                endpoints,
                values,
                requestId,
                member,
            );
            studio.openDetail({
                key: reviewView,
                title: member
                    ? "Review teammate access"
                    : "Review application access",
                label: "Before creating access",
                view: reviewView,
            });
        },
    });
}

let issued: { epoch: number; grant: IssuedInferenceGrant } | null = null;

/**
 * Hands a just-issued secret to the view that shows it, once. The secret never enters
 * Studio state, detail params, storage, the URL or generated examples.
 */
export function takeIssuedGrant(
    studio: Studio,
    id: string,
): IssuedInferenceGrant | null {
    const held = issued;
    if (!held || held.grant.id !== id) return null;
    issued = null;
    return held.epoch === studio.epoch ? held.grant : null;
}

/** The grant without its secret. */
export function withoutSecret({
    token,
    ...record
}: IssuedInferenceGrant): InferenceGrant {
    void token;
    return record;
}

/** Opens one grant: an application's credential or a teammate's chat access. */
export function openInferenceApplication(
    studio: Studio,
    record: Pick<InferenceGrant, "id"> & {
        name?: string;
        member_email?: string;
    },
): void {
    studio.openDetail({
        key: `${applicationView}:${record.id}`,
        title: record.member_email || record.name || record.id,
        label: record.member_email ? "Chat access" : label,
        view: applicationView,
        params: { id: record.id },
    });
}

/**
 * Creates the reviewed access once. An application's secret is shown once; a teammate
 * gets no secret and signs in with their company account.
 */
export async function issueInferenceAccess(studio: Studio): Promise<void> {
    const preview = studio.selected as GrantPreview | null;
    if (preview?.type !== "inference-access-preview" || preview.issuing) return;
    const epoch = studio.epoch;
    preview.issuing = true;
    let grant: InferenceGrant | IssuedInferenceGrant;
    try {
        grant = await studio.post<InferenceGrant | IssuedInferenceGrant>(
            preview.member
                ? "/v1/inference/credentials/members"
                : "/v1/inference/credentials",
            preview.body,
        );
    } catch (error) {
        if (studio.selected === preview) preview.issuing = false;
        throw error;
    }
    if (epoch !== studio.epoch) return;
    if (preview.member || !("token" in grant)) {
        studio.selected = {
            type: "inference-member",
            id: grant.id,
            record: grant,
        };
        openInferenceApplication(studio, grant);
        return;
    }
    const secret = grant as IssuedInferenceGrant;
    const record = withoutSecret(secret);
    issued = { epoch, grant: secret };
    studio.selected = { type: "inference-credential", id: record.id, record };
    studio.openDetail({
        key: `${issuedView}:${record.id}`,
        title: "Save your application credential",
        label,
        view: issuedView,
        params: { id: record.id },
    });
}

/** Asks before revoking access, then shows the access list. */
export function revokeInferenceAccess(studio: Studio, id: string): void {
    const epoch = studio.epoch;
    studio.openForm({
        title: "Revoke access",
        description:
            "New requests will be denied. Already admitted requests can finish; their holds and recorded charges remain.",
        fields: [],
        submitLabel: "Revoke access",
        danger: true,
        onSubmit: async () => {
            await studio.post(
                `/v1/inference/credentials/${encodeURIComponent(id)}/revoke`,
            );
            if (epoch === studio.epoch) openInferenceApplications(studio);
        },
    });
}

/**
 * The copyable examples for a grant's first model. Output is capped at the grant's
 * limit, the endpoint's limit and 128 tokens. They contain no secret.
 */
export function applicationCode(
    endpoints: readonly InferenceEndpoint[],
    record: Pick<InferenceGrant, "models" | "max_output_tokens">,
    access = false,
    origin = exampleOrigin.current(),
) {
    const model = record.models[0].endpoint;
    const endpointLimit =
        endpoints.find((e) => e.config.name === model)?.config.limits
            ?.max_output_tokens || 128;
    return inferenceClientExamples(
        origin,
        model,
        access,
        Math.min(record.max_output_tokens, endpointLimit),
    );
}
