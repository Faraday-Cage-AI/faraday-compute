<script lang="ts">
    import type { DetailViewProps } from "../detail-views.ts";

    let { detail }: DetailViewProps = $props();
</script>

<p>Test view for {detail.params?.id ?? "nothing"}</p>
