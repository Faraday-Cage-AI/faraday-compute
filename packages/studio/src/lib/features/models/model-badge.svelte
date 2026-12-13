<!--
    @component
    A model's evaluation or inference status as a badge, colored by `tone`.
-->
<script lang="ts">
    import {
        Badge,
        type BadgeVariant,
    } from "#lib/components/ui/badge/index.js";
    import type { StatusTone } from "#lib/format/index.ts";

    interface Props {
        label: string;
        tone: StatusTone;
    }

    let { label, tone }: Props = $props();

    const variants: Record<StatusTone, BadgeVariant> = {
        good: "success",
        bad: "destructive",
        warn: "warning",
        purple: "info",
        "": "secondary",
    };
</script>

<Badge variant={variants[tone]}>{label}</Badge>
