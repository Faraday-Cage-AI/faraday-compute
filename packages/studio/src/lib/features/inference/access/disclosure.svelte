<!--
    @component
    A closed disclosure with a text trigger, for details most people skip.
-->
<script lang="ts">
    import type { Snippet } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { cn } from "#lib/utils.js";

    let { title, children }: { title: string; children: Snippet } = $props();
</script>

<Collapsible.Root>
    <Collapsible.Trigger
        class={cn(
            buttonVariants({ variant: "ghost", size: "sm" }),
            "group/disclosure -ml-2.5",
        )}
    >
        <ChevronRightIcon
            data-icon="inline-start"
            class="transition-transform group-data-[state=open]/disclosure:rotate-90"
        />
        {title}
    </Collapsible.Trigger>
    <Collapsible.Content class="flex flex-col gap-3 pt-2">
        {@render children()}
    </Collapsible.Content>
</Collapsible.Root>
