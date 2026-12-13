<!--
    @component
    An endpoint's destination, authentication, limits, data permission and budget.
-->
<script lang="ts">
    import KeyValues from "#lib/components/studio/key-values.svelte";
    import { budgetMoney } from "#lib/format/index.ts";
    import type { InferenceBudget, InferenceEndpointConfig } from "../types.ts";
    import CaptureDetails from "./capture-details.svelte";

    let {
        config,
        budget = null,
    }: {
        config: InferenceEndpointConfig;
        budget?: InferenceBudget | null;
    } = $props();

    const route = $derived(
        config.aws?.private_route as unknown as
            { vpc_id?: string; endpoint_id?: string } | false | undefined,
    );
    const profile = $derived(config.aws?.inference_profile);
    const entries = $derived.by(() => {
        const limits = config.limits;
        const rows: [string, string][] = [
            ["Endpoint", config.name],
            ["Destination", config.base_url ?? ""],
            [
                "Model / revision",
                `${config.model ?? ""} · ${config.model_revision ?? ""}`,
            ],
            ["Reasoning", String(config.reasoning_effort || "Model default")],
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
                    : `$${config.pricing.cached_input_usd_per_million}`,
            ]);
        rows.push(
            [
                "Authentication",
                config.aws
                    ? `AWS IAM · ${config.aws.account_id} · ${config.aws.region}`
                    : `Host variable ${config.api_key_env}`,
            ],
            [
                "Network",
                route
                    ? `VPC ${route.vpc_id} · ${route.endpoint_id}`
                    : config.aws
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
                    ? `Native · ${config.chat_template_ref}`
                    : "Text only",
            ],
            ["Data permission", config.data_policy_ref ?? ""],
        );
        return rows;
    });
</script>

<div class="flex flex-col gap-3">
    <KeyValues {entries} />
    <CaptureDetails {config} />
    <p class="text-xs text-muted-foreground">
        {#if budget}
            {budgetMoney(budget.available_usd)} available of {budgetMoney(
                budget.config.max_usd,
            )}. Reserve {budgetMoney(budget.config.reserve_per_request_usd)} per request.
            {budget.enabled ? "" : "Budget paused."}
            {budget.can_dispatch
                ? ""
                : "Requests are currently blocked by the budget."} Budget balances
            can change; this is not a provider billing cap.
        {:else}
            An available shared budget is required before sending a request.
        {/if}
    </p>
    <p class="text-xs text-muted-foreground">
        {#if config.pricing}
            Token rates: ${config.pricing.input_usd_per_million} input / ${config
                .pricing.output_usd_per_million} output per million. Reviewed {config
                .pricing.reviewed_on} · {config.pricing.source}.
        {:else}
            Token prices are not configured. Cost estimates remain unknown.
        {/if}
    </p>
</div>
