<!--
    @component
    An endpoint's budget in the playground settings: available, held and charged amounts,
    with "Review budget" when `review` is set. Owned by the budgets track.
-->
<script lang="ts">
    import type { InferenceEndpoint } from "../types.ts";

    let {
        endpoint,
        review = true,
    }: { endpoint: InferenceEndpoint | undefined; review?: boolean } = $props();
</script>

{#if endpoint && review}
    <span class="sr-only">{endpoint.config.name}</span>
{/if}
