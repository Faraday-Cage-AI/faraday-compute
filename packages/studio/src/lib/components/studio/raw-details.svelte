<!--
    @component
    A closed disclosure that shows `value` as pretty-printed JSON when expanded.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { json } from "#lib/format/index.ts";
    import { cn } from "#lib/utils.js";

    interface Props {
        value: unknown;
        /** Text of the trigger. */
        title?: string;
    }

    let { value, title = "Raw JSON" }: Props = $props();
</script>

<Collapsible.Root>
    <Collapsible.Trigger
        class={cn(
            buttonVariants({ variant: "ghost", size: "sm" }),
            "group/raw -ml-2.5",
        )}
    >
        <ChevronRightIcon
            data-icon="inline-start"
            class="transition-transform group-data-[state=open]/raw:rotate-90"
        />
        {title}
    </Collapsible.Trigger>
    <Collapsible.Content>
        <pre
            class="mt-2 max-h-96 overflow-auto rounded-md bg-muted p-3 font-mono text-xs">{json(
                value,
            )}</pre>
    </Collapsible.Content>
</Collapsible.Root>
