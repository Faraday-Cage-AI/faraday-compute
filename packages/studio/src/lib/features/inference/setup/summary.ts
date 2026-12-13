import { budgetMoney } from "#lib/format/index.ts";
import type { InferenceBudget } from "../types.ts";
import type { SetupConfig } from "./types.ts";

export type SummaryRow = readonly [label: string, value: string];

export interface SetupSummary {
    rows: SummaryRow[];
    /** What trace capture records. */
    capture: string;
    /** Who approved captured content, when content is captured. */
    permission: string;
    budgetNote: string;
    pricingNote: string;
}

const dollars = (value: unknown) => `$${String(value)}`;

/** The reviewed choices of an endpoint setup, its capture policy, budget and prices. */
export function setupSummary(
    config: SetupConfig,
    budget?: InferenceBudget | null,
): SetupSummary {
    const aws = config.aws;
    const limits = config.limits;
    const profile = aws?.inference_profile;
    const rows: SummaryRow[] = [
        ["Endpoint", config.name],
        ["Destination", String(config.base_url ?? "")],
        [
            "Model / revision",
            `${config.model ?? ""} · ${config.model_revision ?? ""}`,
        ],
        ["Reasoning", config.reasoning_effort || "Model default"],
        [
            "Sampling",
            config.temperature == null
                ? "Model default"
                : `Temperature ${config.temperature}`,
        ],
    ];
    if (config.pricing)
        rows.push([
            "Cached input / 1M",
            config.pricing.cached_input_usd_per_million == null
                ? "All input at standard rate"
                : dollars(config.pricing.cached_input_usd_per_million),
        ]);
    rows.push(
        [
            "Authentication",
            aws
                ? `AWS IAM · ${aws.account_id ?? ""} · ${aws.region ?? ""}`
                : `Host variable ${config.api_key_env ?? ""}`,
        ],
        [
            "Network",
            aws?.private_route
                ? `VPC ${aws.private_route.vpc_id ?? ""} · ${aws.private_route.endpoint_id ?? ""}`
                : aws
                  ? "Regional AWS endpoint; private route not required"
                  : "Configured URL; network access not checked",
        ],
    );
    if (profile)
        rows.push(
            [
                "Processing regions",
                (profile.destination_regions ?? []).join(", "),
            ],
            [
                "Routing review",
                profile.reviewed_sha256
                    ? "Digest recorded; checked before every request"
                    : "Review required before requests",
            ],
        );
    rows.push(
        [
            "Budget",
            budget?.config.name || config.budget || "Attach before sending",
        ],
        ["Request allowance", String(limits?.max_requests ?? "")],
        [
            "Input / output",
            `${limits?.max_input_chars} characters / ${limits?.max_output_tokens} tokens`,
        ],
        [
            "Concurrency / timeout",
            `${limits?.max_concurrency} in flight / ${limits?.timeout_seconds} seconds`,
        ],
        [
            "Tools",
            config.tool_calling === "native"
                ? `Native · ${config.chat_template_ref ?? ""}`
                : "Text only",
        ],
        ["Data permission", String(config.data_policy_ref ?? "")],
    );
    const consent = config.trace?.consent;
    const days = consent?.retention_days;
    const capture = consent
        ? `Selected content: ${consent.fields.join(", ")}. Kept for ${days} ${days === 1 ? "day" : "days"}.`
        : config.trace
          ? "Metadata only, kept for seven days."
          : "Off. Request accounting still records metadata.";
    const permission = consent?.policy
        ? `Permission: ${consent.policy.rights_ref ?? ""} · ${consent.policy.approved_by ?? ""}`
        : "";
    const budgetNote = budget
        ? [
              `${budgetMoney(budget.available_usd)} available of ${budgetMoney(budget.config.max_usd)}.`,
              `Reserve ${budgetMoney(budget.config.reserve_per_request_usd)} per request.`,
              budget.enabled ? "" : "Budget paused.",
              budget.can_dispatch
                  ? ""
                  : "Requests are currently blocked by the budget.",
              "Budget balances can change; this is not a provider billing cap.",
          ]
              .filter(Boolean)
              .join(" ")
        : "An available shared budget is required before sending a request.";
    const pricing = config.pricing;
    const pricingNote = pricing
        ? `Token rates: ${dollars(pricing.input_usd_per_million)} input / ${dollars(pricing.output_usd_per_million)} output per million. Reviewed ${pricing.reviewed_on} · ${pricing.source}.`
        : "Token prices are not configured. Cost estimates remain unknown.";
    return { rows, capture, permission, budgetNote, pricingNote };
}
