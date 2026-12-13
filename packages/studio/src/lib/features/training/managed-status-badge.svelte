<!--
    @component
    A managed run's status as a badge: "Serving" and "Weights ready" are good, failures
    and runs needing attention are bad.
-->
<script lang="ts">
    import {
        Badge,
        type BadgeVariant,
    } from "#lib/components/ui/badge/index.js";
    import type { StatusTone } from "#lib/format/index.ts";
    import { managedStatusLabel, managedStatusTone } from "./managed.ts";
    import type { ManagedRun } from "./types.ts";

    interface Props {
        run: Partial<ManagedRun>;
    }

    let { run }: Props = $props();

    const variants: Record<StatusTone, BadgeVariant> = {
        good: "success",
        bad: "destructive",
        warn: "warning",
        purple: "info",
        "": "secondary",
    };
</script>

<Badge variant={variants[managedStatusTone(run)]}>
    {managedStatusLabel(run)}
</Badge>
