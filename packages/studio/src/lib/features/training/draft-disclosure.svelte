<!--
    @component
    A closed disclosure with a title and arbitrary content, as the learning draft and
    recorded run details use for their secondary sections.
-->
<script lang="ts">
    import type { Snippet } from "svelte";
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { cn } from "#lib/utils.js";

    interface Props {
        title: string;
        open?: boolean;
        children: Snippet;
    }

    let { title, open = $bindable(false), children }: Props = $props();
</script>

<Collapsible.Root bind:open>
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
    <Collapsible.Content>
        <div class="pt-2 pb-3">{@render children()}</div>
    </Collapsible.Content>
</Collapsible.Root>
