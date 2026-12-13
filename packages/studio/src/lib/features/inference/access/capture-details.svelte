<!--
    @component
    What an endpoint records about its requests: off, metadata only or consented content.
-->
<script lang="ts">
    import type { InferenceEndpointConfig } from "../types.ts";

    let { config }: { config: InferenceEndpointConfig } = $props();

    const consent = $derived(config.trace?.consent);
    const description = $derived(
        consent
            ? `Selected content: ${consent.fields.join(", ")}. Kept for ${consent.retention_days} ${consent.retention_days === 1 ? "day" : "days"}.`
            : config.trace
              ? "Metadata only, kept for seven days."
              : "Off. Request accounting still records metadata.",
    );
</script>

<div class="flex flex-col gap-1 text-sm">
    <span class="text-xs font-medium text-muted-foreground">Trace capture</span>
    <p>{description}</p>
    {#if consent}
        <small class="text-xs text-muted-foreground">
            Permission: {consent.policy.rights_ref} · {consent.policy
                .approved_by}
        </small>
    {/if}
</div>
