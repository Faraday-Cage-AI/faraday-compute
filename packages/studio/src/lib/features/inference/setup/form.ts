import type {
    ProviderCatalog,
    ProviderPreset,
} from "#lib/features/developer/types.ts";
import { budgetMoney } from "#lib/format/index.ts";
import {
    initialValue,
    slugField,
    type FieldPatch,
    type FieldSpec,
    type FieldValues,
    type FormValues,
} from "#lib/forms/index.ts";
import type { InferenceBudget } from "../types.ts";
import type { SetupConfig, SetupDraft } from "./types.ts";

const defaultKeyEnv = "PRIVATE_MODEL_API_KEY";

/** Every field of the endpoint setup form. Fields that do not apply are hidden, not removed. */
export function setupFields(
    catalog: ProviderCatalog,
    budgets: readonly InferenceBudget[],
): FieldSpec[] {
    return [
        {
            name: "provider",
            label: "Provider",
            required: true,
            value: "bedrock",
            options: catalog.providers.map((p) => ({
                value: p.id,
                label: p.name,
            })),
        },
        { name: "provider_note", label: "", type: "note", live: true },
        slugField("name", "Endpoint name", "my-model"),
        {
            name: "budget",
            label: "Inference budget",
            value: "",
            options: [
                { value: "", label: "Attach after registration" },
                ...budgets.map((b) => ({
                    value: b.config.name,
                    label: `${b.config.name} · ${budgetMoney(b.available_usd)} available`,
                })),
            ],
            hint: "Attach a budget before sending requests.",
        },
        {
            name: "auth_mode",
            label: "AWS authentication",
            value: "iam",
            required: true,
            options: [
                { value: "iam", label: "IAM role or local profile" },
                { value: "key", label: "Existing Bedrock API key" },
            ],
            hint: "AWS credentials stay on the host.",
        },
        {
            name: "aws.bedrock_api",
            label: "Bedrock interface",
            value: "converse",
            advanced: true,
            options: [
                {
                    value: "converse",
                    label: "Converse · Claude and other supported models",
                },
                {
                    value: "chat-completions",
                    label: "Chat Completions · compatible models only",
                },
            ],
        },
        {
            name: "aws_routing",
            label: "Model routing",
            value: "regional",
            options: [
                { value: "regional", label: "One AWS region" },
                { value: "profile", label: "Reviewed region group" },
            ],
            hint: "Review all destination regions before sending data.",
        },
        {
            name: "aws.inference_profile.identifier",
            label: "Inference profile ID",
            required: true,
            placeholder: "us.anthropic.claude-sonnet-4-6",
        },
        {
            name: "aws.inference_profile.destination_regions",
            label: "Approved destination regions",
            required: true,
            placeholder: "us-east-1, us-east-2, us-west-2",
            hint: "AWS may process requests in any listed region. Changes block new requests.",
        },
        {
            name: "aws.inference_profile.reviewed_sha256",
            label: "Reviewed routing digest",
            advanced: true,
            pattern: "[a-f0-9]{64}",
            maxLength: 64,
            hint: "The AWS check provides this digest. Review it before enabling requests.",
        },
        {
            name: "aws.account_id",
            label: "AWS account ID",
            required: true,
            pattern: "[0-9]{12}",
            maxLength: 12,
            placeholder: "123456789012",
            hint: "Requests stop if the host signs in to a different account.",
        },
        {
            name: "aws.profile",
            label: "Local AWS profile",
            maxLength: 100,
            pattern: "[A-Za-z0-9_.-]{1,100}",
            advanced: true,
            hint: "Optional. Leave blank on EKS to use the workload role and standard AWS credential chain.",
        },
        {
            name: "network_mode",
            label: "VPC connection",
            value: "regional",
            required: true,
            options: [
                { value: "regional", label: "Add later" },
                { value: "private", label: "Use an existing VPC endpoint" },
            ],
            hint: "Add later uses the regional AWS endpoint without enforcing a private route.",
        },
        {
            name: "aws.private_route.vpc_id",
            label: "VPC ID",
            required: true,
            pattern: "vpc-([a-f0-9]{8}|[a-f0-9]{17})",
            placeholder: "vpc-…",
        },
        {
            name: "aws.private_route.endpoint_id",
            label: "VPC endpoint ID",
            required: true,
            pattern: "vpce-([a-f0-9]{8}|[a-f0-9]{17})",
            placeholder: "vpce-…",
            hint: "The bedrock-runtime interface endpoint. Private DNS must be enabled.",
        },
        {
            name: "aws.private_route.policy_sha256",
            label: "Reviewed endpoint policy SHA-256",
            pattern: "[a-f0-9]{64}",
            maxLength: 64,
            advanced: true,
            hint: "Optional for checking. Required before private inference. See the access plan for review steps.",
        },
        {
            name: "model",
            label: "Model ID",
            required: true,
            maxLength: 200,
            hint: "The exact model ID accepted by your endpoint.",
        },
        {
            name: "model_revision",
            label: "Model revision",
            required: true,
            maxLength: 200,
            hint: "Record the deployed version. This label does not pin a changing provider alias.",
        },
        {
            name: "tool_calling",
            label: "Tool support",
            value: "disabled",
            required: true,
            options: [
                { value: "disabled", label: "Text only" },
                { value: "native", label: "Native function calls" },
            ],
            hint: "Enable when this model and server support sequential function calls. Needed for workflow RL comparisons.",
        },
        {
            name: "chat_template_ref",
            label: "Template or provider contract",
            required: true,
            maxLength: 500,
            hint: "Record the deployed template and parser version. For a managed model, reference the provider's tool contract and state that its template is private.",
        },
        {
            name: "chat_template_sha256",
            label: "Chat template SHA-256",
            pattern: "[a-f0-9]{64}",
            maxLength: 64,
            advanced: true,
            hint: "Optional for managed providers. For your own model, use the training report's template hash and verify the server uses that file.",
        },
        {
            name: "base_url",
            label: "Base URL",
            type: "url",
            required: true,
            placeholder: "https://model.example.com/v1",
            maxLength: 2000,
        },
        {
            name: "api_key_env",
            label: "Credential variable name",
            required: true,
            value: defaultKeyEnv,
            pattern: "[A-Z][A-Z0-9_]{0,100}",
            hint: "Variable name only. OpenAI and Anthropic also accept a key per reply in the playground.",
        },
        {
            name: "region",
            label: "AWS region",
            required: true,
            hint: "Choose the region approved for your data. Model access must be enabled in your AWS account.",
            placeholder: "us-east-1",
            maxLength: 40,
        },
        {
            name: "data_policy_ref",
            label: "Data permission reference",
            required: true,
            maxLength: 1000,
            placeholder: "Internal approval or provider data agreement",
            hint: "Confirm what data may be sent to this destination.",
        },
        {
            name: "capture_metadata",
            label: "Capture request metadata in the trace inbox",
            type: "checkbox",
            hint: "By default, save IDs, timing, token counts and outcomes for seven days.",
        },
        {
            name: "capture_evaluation",
            label: "Also keep prompts and replies for evaluation",
            type: "checkbox",
            hint: "Applies to every request on this endpoint. Use a dedicated endpoint for blind review. This gives no training permission.",
        },
        slugField("trace.project", "Trace project", "workflow-review"),
        slugField("trace.workflow", "Trace workflow", "shipment-review"),
        {
            name: "trace.evidence_kind",
            label: "Trace data origin",
            value: "",
            required: true,
            options: [
                { value: "", label: "Choose data origin" },
                { value: "synthetic", label: "Synthetic test data" },
                { value: "customer", label: "Approved customer data" },
            ],
        },
        {
            name: "evaluation.rights_ref",
            label: "Evaluation permission reference",
            maxLength: 1000,
            hint: "Use the same approval, approver and project for both endpoints.",
        },
        {
            name: "evaluation.approved_by",
            label: "Permission approved by",
            maxLength: 160,
        },
        {
            name: "evaluation.redaction_ref",
            label: "Content redaction check",
            maxLength: 1000,
            placeholder: "How private fields are removed",
        },
        {
            name: "evaluation.retention_days",
            label: "Keep prompts and replies for (days)",
            type: "number",
            min: 1,
            max: 30,
            value: 1,
        },
        {
            name: "limits.max_requests",
            label: "Total request allowance",
            type: "number",
            value: 20,
            min: 1,
            max: 10000,
            required: true,
            hint: "Includes failed attempts. Enabling again does not reset this count.",
        },
        {
            name: "limits.max_output_tokens",
            label: "Max output tokens",
            type: "number",
            value: 512,
            min: 1,
            max: 8192,
            required: true,
        },
        {
            name: "limits.max_input_chars",
            label: "Max conversation characters",
            type: "number",
            value: 16000,
            min: 1,
            max: 128000,
            required: true,
            advanced: true,
        },
        {
            name: "limits.max_concurrency",
            label: "Requests in flight",
            type: "number",
            value: 1,
            min: 1,
            max: 8,
            required: true,
            advanced: true,
        },
        {
            name: "limits.timeout_seconds",
            label: "Socket timeout in seconds",
            type: "number",
            value: 30,
            min: 1,
            max: 120,
            required: true,
            advanced: true,
        },
        {
            name: "completion_limit_parameter",
            label: "Token limit parameter",
            value: "",
            options: [
                { value: "", label: "Provider default" },
                "max_tokens",
                "max_completion_tokens",
            ],
            advanced: true,
        },
        {
            name: "sampling",
            label: "Sampling",
            value: "zero",
            required: true,
            options: [
                { value: "zero", label: "Temperature 0" },
                { value: "default", label: "Omit temperature" },
            ],
            advanced: true,
        },
        {
            name: "reasoning_effort",
            label: "Reasoning effort",
            value: "",
            options: [
                { value: "", label: "Model default" },
                "none",
                "minimal",
                "low",
                "medium",
                "high",
                "xhigh",
                "max",
            ],
            hint: "Use a value supported by the exact model. Reasoning counts toward output tokens and cost.",
            advanced: true,
        },
        {
            name: "pricing.input_usd_per_million",
            label: "Input USD per million tokens",
            type: "number",
            min: 0,
            max: 10000,
            step: "any",
            advanced: true,
        },
        {
            name: "pricing.output_usd_per_million",
            label: "Output USD per million tokens",
            type: "number",
            min: 0,
            max: 10000,
            step: "any",
            advanced: true,
        },
        {
            name: "pricing.cached_input_usd_per_million",
            label: "Cached input USD per million tokens",
            type: "number",
            min: 0,
            max: 10000,
            step: "any",
            advanced: true,
            hint: "Optional. If set, a response must report cached-token usage for a cost estimate.",
        },
        {
            name: "pricing.reviewed_on",
            label: "Prices reviewed on",
            type: "date",
            advanced: true,
        },
        {
            name: "pricing.source",
            label: "Price source",
            maxLength: 1000,
            advanced: true,
            hint: "Input and output rates, review date and source are required. Cached input is optional. Estimates are not invoices.",
        },
    ];
}

function preset(
    catalog: ProviderCatalog,
    id: unknown,
): ProviderPreset | undefined {
    return catalog.providers.find((p) => p.id === id);
}

/** What the chosen provider, authentication, interface and routing make applicable. */
export function setupMode(catalog: ProviderCatalog, values: FormValues) {
    const provider = String(values.provider ?? "");
    const frontier =
        preset(catalog, provider)?.workflow_protocol === "json_actions";
    const iam = provider === "bedrock" && values.auth_mode === "iam";
    const converse = iam && values["aws.bedrock_api"] === "converse";
    const profile = converse && values.aws_routing === "profile";
    const privateRoute = iam && values.network_mode === "private";
    return { provider, frontier, iam, converse, profile, privateRoute };
}

const awsFields = [
    "base_url",
    "api_key_env",
    "region",
    "auth_mode",
    "aws.account_id",
    "aws.profile",
    "aws.bedrock_api",
    "aws_routing",
    "aws.inference_profile.identifier",
    "aws.inference_profile.destination_regions",
    "aws.inference_profile.reviewed_sha256",
    "network_mode",
    "aws.private_route.vpc_id",
    "aws.private_route.endpoint_id",
    "aws.private_route.policy_sha256",
] as const;

/**
 * Hides the fields the chosen provider does not use: AWS IAM, Converse, region groups and
 * VPC endpoints for Bedrock; a base URL for custom endpoints; a credential variable for
 * key-based providers; trace fields unless capture is on; template fields unless native
 * tools are chosen. Hidden fields keep their values and are not submitted.
 */
export function setupFieldUpdate(
    catalog: ProviderCatalog,
    values: FormValues,
): Record<string, FieldPatch> {
    const { provider, frontier, iam, converse, profile, privateRoute } =
        setupMode(catalog, values);
    const patches: Record<string, FieldPatch> = {};
    const toolsFixed = frontier || converse;
    patches.tool_calling = { hidden: toolsFixed };
    patches.reasoning_effort = {
        hidden: !["openai", "gemini", "river", "custom"].includes(provider),
    };
    const capture = Boolean(values.capture_metadata);
    patches.capture_evaluation = { hidden: !capture, disabled: !capture };
    const evaluate = capture && values.capture_evaluation === true;
    for (const name of [
        "rights_ref",
        "approved_by",
        "redaction_ref",
        "retention_days",
    ])
        patches["evaluation." + name] = {
            hidden: !evaluate,
            disabled: !evaluate,
            required: evaluate,
        };
    for (const name of [
        "trace.project",
        "trace.workflow",
        "trace.evidence_kind",
    ])
        patches[name] = { hidden: !capture };
    const native = !toolsFixed && values.tool_calling === "native";
    for (const name of ["chat_template_ref", "chat_template_sha256"])
        patches[name] = { hidden: !native };
    for (const name of awsFields) {
        let hidden: boolean;
        if (name.startsWith("aws.inference_profile.")) hidden = !profile;
        else if (name === "aws_routing") hidden = !converse;
        else if (name.startsWith("aws.private_route.")) hidden = !privateRoute;
        else if (
            [
                "aws.account_id",
                "aws.profile",
                "aws.bedrock_api",
                "network_mode",
            ].includes(name)
        )
            hidden = !iam;
        else if (name === "api_key_env") hidden = iam;
        else if (name === "region" || name === "auth_mode")
            hidden = provider !== "bedrock";
        else hidden = provider !== "custom";
        patches[name] = { hidden };
    }
    const note = iam
        ? "Uses the host's AWS identity. Check the account and region before approval."
        : (preset(catalog, provider)?.note ?? "");
    patches.provider_note = { label: note, hidden: !note };
    return patches;
}

/**
 * Keeps the values consistent with the provider: a new provider resets sampling, the token
 * limit parameter and reasoning effort to its defaults; JSON-action presets and Bedrock
 * Converse are text only; an unedited credential variable follows the provider's preset.
 */
export function normalizeSetup(
    catalog: ProviderCatalog,
    values: FormValues,
    providerChanged: boolean,
): void {
    const { provider, frontier, converse } = setupMode(catalog, values);
    const found = preset(catalog, provider);
    if (providerChanged) {
        values.sampling = frontier ? "default" : "zero";
        values.completion_limit_parameter = "";
        values.reasoning_effort = "";
    }
    if (frontier || converse) values.tool_calling = "disabled";
    const defaults = [
        defaultKeyEnv,
        ...catalog.providers.map((p) => p.api_key_env),
    ];
    if (defaults.includes(values.api_key_env as string | null))
        values.api_key_env = found?.api_key_env || defaultKeyEnv;
}

/** The form values a draft restores, converted to each field's control value. */
export function draftValues(
    fields: readonly FieldSpec[],
    draft: SetupDraft | null | undefined,
): FormValues {
    const values: FormValues = {};
    if (!draft) return values;
    for (const field of fields) {
        if (field.type === "note" || !Object.hasOwn(draft, field.name))
            continue;
        values[field.name] = initialValue({
            ...field,
            value: draft[field.name] as FieldSpec["value"],
        });
    }
    return values;
}

const ignored = new Set([
    "sampling",
    "auth_mode",
    "network_mode",
    "aws_routing",
    "capture_metadata",
    "capture_evaluation",
]);

type Nested = Record<string, unknown>;

const child = (parent: Nested, key: string): Nested =>
    (parent[key] ??= {}) as Nested;

/** The `POST /v1/inference/configuration` body for the parsed form values. */
export function setupRequest(values: FieldValues, tenant = ""): Nested {
    const setup: Nested = {
        limits: {},
        temperature: values.sampling === "zero" ? 0 : null,
    };
    for (const [key, value] of Object.entries(values)) {
        if (key.startsWith("limits."))
            child(setup, "limits")[key.slice(7)] = value;
        else if (key.startsWith("aws.private_route."))
            child(child(setup, "aws"), "private_route")[key.slice(18)] = value;
        else if (key.startsWith("aws.inference_profile."))
            child(child(setup, "aws"), "inference_profile")[key.slice(22)] =
                key.endsWith("destination_regions")
                    ? String(value)
                          .split(",")
                          .map((x) => x.trim())
                          .filter(Boolean)
                    : value;
        else if (key.startsWith("aws."))
            child(setup, "aws")[key.slice(4)] = value;
        else if (key.startsWith("pricing."))
            child(setup, "pricing")[key.slice(8)] = value;
        else if (key.startsWith("trace."))
            child(setup, "trace")[key.slice(6)] = value;
        else if (!ignored.has(key) && !key.startsWith("evaluation."))
            setup[key] = value;
    }
    if (values.capture_metadata) {
        const trace = child(setup, "trace");
        trace.source_kind = "inference";
        trace.source_ref = `inference:${String(values.name)}`;
        if (values.capture_evaluation === true) {
            const approvedBy = values["evaluation.approved_by"];
            if (
                !tenant ||
                !approvedBy ||
                !values["evaluation.rights_ref"] ||
                !values["evaluation.redaction_ref"] ||
                !values["evaluation.retention_days"]
            )
                throw new Error(
                    "Check workspace access, approval, redaction and retention for evaluation.",
                );
            trace.consent = {
                fields: ["input", "output"],
                retention_days: values["evaluation.retention_days"],
                redaction_ref: values["evaluation.redaction_ref"],
                policy: {
                    tenant,
                    project: trace.project,
                    principals: [approvedBy],
                    approved_by: approvedBy,
                    rights_ref: values["evaluation.rights_ref"],
                    allowed_uses: ["evaluation"],
                },
            };
        }
    }
    if (values.provider === "bedrock" && values.auth_mode === "iam")
        child(setup, "aws").region = values.region;
    return setup;
}

function urlRegion(url: unknown): string | undefined {
    try {
        return new URL(String(url)).hostname.split(".")[1];
    } catch {
        return undefined;
    }
}

/** The setup form's values for a saved configuration, so a resumed setup shows its choices. */
export function setupDraftFromConfig(config: SetupConfig): SetupDraft {
    const fields: SetupDraft = {
        ...config,
        sampling: config.temperature === null ? "default" : "zero",
        auth_mode: config.aws ? "iam" : "key",
        network_mode: config.aws?.private_route ? "private" : "regional",
        aws_routing: config.aws?.inference_profile ? "profile" : "regional",
        region: config.aws?.region || urlRegion(config.base_url),
        capture_metadata: Boolean(config.trace),
    };
    for (const group of ["limits", "pricing", "trace", "aws"] as const)
        for (const [name, value] of Object.entries(config[group] || {}))
            if (!["private_route", "inference_profile"].includes(name))
                fields[`${group}.${name}`] = value;
    for (const [name, value] of Object.entries(config.aws?.private_route || {}))
        fields[`aws.private_route.${name}`] = value;
    for (const [name, value] of Object.entries(
        config.aws?.inference_profile || {},
    ))
        fields[`aws.inference_profile.${name}`] = Array.isArray(value)
            ? value.join(", ")
            : value;
    return fields;
}

/**
 * Whether a saved configuration holds choices the setup form cannot show: an imported
 * capture policy or a temperature other than 0 or omitted. Those open in the JSON editor.
 */
export function needsJsonEditor(config: SetupConfig): boolean {
    const trace = config.trace;
    const importedTrace = Boolean(
        trace &&
        (trace.consent ||
            trace.code_revision ||
            trace.model ||
            trace.release ||
            trace.source_kind !== "inference" ||
            trace.source_ref !== `inference:${config.name}`),
    );
    return importedTrace || ![0, null].includes(config.temperature as never);
}
