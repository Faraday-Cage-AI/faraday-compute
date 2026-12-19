<script lang="ts">
    import { Command as CommandPrimitive } from "bits-ui";
    import CheckIcon from "@lucide/svelte/icons/check";
    import { cn } from "#lib/utils.js";

    let {
        ref = $bindable(null),
        class: className,
        children,
        ...restProps
    }: CommandPrimitive.ItemProps = $props();
</script>

<CommandPrimitive.Item
    bind:ref
    data-slot="command-item"
    class={cn(
        "group/command-item relative flex min-h-11 cursor-pointer items-center gap-3 rounded-sm px-3 py-2 text-base outline-hidden select-none in-data-[slot=dialog-content]:rounded-lg! data-selected:bg-accent data-selected:text-accent-foreground md:min-h-10 [&_svg]:pointer-events-none [&_svg]:shrink-0 [&_svg:not([class*='size-'])]:size-4 data-selected:**:[svg]:text-primary",
        "data-disabled:pointer-events-none data-disabled:opacity-50",
        className,
    )}
    {...restProps}
>
    {@render children?.()}
    <CheckIcon
        class="ml-auto opacity-0 group-has-data-[slot=command-shortcut]/command-item:hidden group-data-[checked=true]/command-item:opacity-100"
    />
</CommandPrimitive.Item>
