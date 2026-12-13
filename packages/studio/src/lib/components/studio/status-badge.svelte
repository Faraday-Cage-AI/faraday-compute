<!--
    @component
    A status as a badge. The text is `labelStatus(status)`; the color comes from
    `statusTone(status)` unless `tone` is given.
-->
<script lang="ts">
    import {
        Badge,
        type BadgeVariant,
    } from "#lib/components/ui/badge/index.js";
    import {
        labelStatus,
        statusTone,
        type StatusTone,
    } from "#lib/format/index.ts";

    interface Props {
        status: unknown;
        /** Overrides the tone derived from the status. */
        tone?: StatusTone;
    }

    let { status, tone }: Props = $props();

    const variants: Record<StatusTone, BadgeVariant> = {
        good: "success",
        bad: "destructive",
        warn: "warning",
        purple: "info",
        "": "secondary",
    };

    const variant = $derived(variants[tone ?? statusTone(status)]);
</script>

<Badge {variant}>{labelStatus(status)}</Badge>
