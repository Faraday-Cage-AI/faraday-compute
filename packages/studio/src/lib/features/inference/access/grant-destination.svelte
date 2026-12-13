<!--
    @component
    One model a grant allows: where requests go, what is recorded and what each request holds.
-->
<script lang="ts">
    import { budgetMoney } from "#lib/format/index.ts";
    import type { InferenceEndpoint } from "../types.ts";
    import CaptureDetails from "./capture-details.svelte";

    let { endpoint }: { endpoint: InferenceEndpoint } = $props();

    const config = $derived(endpoint.config);
</script>

<article class="flex flex-col gap-1 rounded-md border p-3 text-sm">
    <strong>{config.name}</strong>
    <p class="text-muted-foreground">
        {config.model} · {config.model_revision}
    </p>
    <code class="break-all">{config.base_url}</code>
    <p>{config.data_policy_ref}</p>
    <CaptureDetails {config} />
    <p class="text-xs text-muted-foreground">
        {budgetMoney(endpoint.budget?.config.reserve_per_request_usd)} reserved per
        request from {endpoint.budget?.config.name}.
    </p>
</article>
