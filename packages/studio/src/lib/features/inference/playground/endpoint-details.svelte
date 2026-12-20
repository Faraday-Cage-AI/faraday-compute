<!--
    @component
    The chosen endpoint's destination, allowance, limits, data permission, trace capture
    and pricing, or the three steps to a first model when none is chosen. Configuration
    only; availability is checked when a request is sent.
-->
<script lang="ts">
    import { Badge } from "#lib/components/ui/badge/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import { inferenceKeyProvider } from "../key-provider.ts";
    import type { InferenceEndpoint } from "../types.ts";

    let { endpoint }: { endpoint: InferenceEndpoint | undefined } = $props();

    const config = $derived(endpoint?.config);
    const consent = $derived(config?.trace?.consent);
    const days = (n: number) => `${n} ${n === 1 ? "day" : "days"}`;
    const credential = $derived(
        config?.aws
            ? "AWS IAM"
            : endpoint?.credential_configured
              ? "Key configured"
              : inferenceKeyProvider(endpoint)
                ? "Use your key"
                : "Key missing",
    );
</script>

<Card.Root size="sm">
    <Card.Header>
        <Card.Title>
            <h3>{config ? "Endpoint details" : "Start with a model"}</h3>
        </Card.Title>
    </Card.Header>
    <Card.Content class="flex flex-col gap-3 text-sm">
        {#if endpoint && config}
            <div class="flex flex-wrap gap-2">
                <Badge variant={endpoint.enabled ? "success" : "secondary"}>
                    {endpoint.enabled ? "Enabled" : "Disabled"}
                </Badge>
                <Badge
                    variant={config.aws || endpoint.credential_configured
                        ? "secondary"
                        : "warning"}
                >
                    {credential}
                </Badge>
            </div>
            <p class="text-xs text-muted-foreground">
                {config.aws
                    ? "Identity is checked again on every request."
                    : "Configuration only. Availability is checked when you send."}
            </p>
            <div class="flex flex-col gap-0.5">
                <span class="text-xs text-muted-foreground uppercase">
                    Destination
                </span>
                <strong class="font-medium">{config.model}</strong>
                <code class="font-mono text-xs break-all">
                    {config.base_url}
                </code>
                <small class="text-xs text-muted-foreground">
                    Revision: {config.model_revision}
                </small>
            </div>
            <div class="flex items-baseline gap-2">
                <strong class="text-xl font-semibold tabular-nums">
                    {endpoint.requests_remaining}
                </strong>
                <span>
                    endpoint slots left
                    {#if config.limits}
                        <small class="text-xs text-muted-foreground">
                            of {config.limits.max_requests} total
                        </small>
                    {/if}
                </span>
            </div>
            {#if config.limits}
                <dl
                    class="grid grid-cols-[minmax(6rem,max-content)_minmax(0,1fr)] gap-x-4 gap-y-1"
                >
                    <dt class="text-muted-foreground">Output ceiling</dt>
                    <dd>
                        {config.limits.max_output_tokens.toLocaleString()} tokens
                    </dd>
                    <dt class="text-muted-foreground">Conversation limit</dt>
                    <dd>
                        {config.limits.max_input_chars.toLocaleString()} characters
                    </dd>
                    <dt class="text-muted-foreground">In flight</dt>
                    <dd>
                        {endpoint.pending ?? 0} / {config.limits
                            .max_concurrency}
                    </dd>
                </dl>
            {/if}
            <div class="flex flex-col gap-0.5">
                <span class="text-xs text-muted-foreground uppercase">
                    Data permission
                </span>
                <p>{config.data_policy_ref}</p>
            </div>
            <div class="flex flex-col gap-0.5">
                <span class="text-xs text-muted-foreground uppercase">
                    Trace capture
                </span>
                <p>
                    {consent
                        ? `Selected content: ${consent.fields.join(", ")}. Kept for ${days(consent.retention_days)}.`
                        : config.trace
                          ? "Metadata only, kept for seven days."
                          : "Off. Request accounting still records metadata."}
                </p>
                {#if consent}
                    <small class="text-xs text-muted-foreground">
                        Permission: {consent.policy.rights_ref} · {consent
                            .policy.approved_by}
                    </small>
                {/if}
            </div>
            <p class="text-xs text-muted-foreground">
                {config.pricing
                    ? `Token estimate uses operator rates reviewed ${config.pricing.reviewed_on}. Source: ${config.pricing.source}. Other charges may apply.`
                    : "No token prices configured. Cost stays unknown."}
            </p>
            <p class="text-xs text-muted-foreground">
                Failed requests count and keep their budget hold. The local
                allowance does not cap your provider bill.
            </p>
        {:else}
            <ol class="flex flex-col gap-2">
                <li class="flex flex-col">
                    <strong class="font-medium">Choose your endpoint</strong>
                    <span class="text-muted-foreground">
                        Amazon Bedrock first. Your private AWS endpoint when
                        ready.
                    </span>
                </li>
                <li class="flex flex-col">
                    <strong class="font-medium">Set a shared budget</strong>
                    <span class="text-muted-foreground">
                        Start small. Review holds and charges as you go.
                    </span>
                </li>
                <li class="flex flex-col">
                    <strong class="font-medium">
                        Register once, use anywhere
                    </strong>
                    <span class="text-muted-foreground">
                        Studio, CLI and API share the same limits.
                    </span>
                </li>
            </ol>
        {/if}
    </Card.Content>
</Card.Root>
