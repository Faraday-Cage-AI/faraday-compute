<script lang="ts">
    import type { DetailViewProps } from "#lib/shell/detail-views.ts";

    let { detail }: DetailViewProps = $props();
</script>

<p class="text-sm text-muted-foreground">{detail.title} cannot be shown yet.</p>
