<script lang="ts">
    import * as Tooltip from "#lib/components/ui/tooltip/index.js";
    import { rememberSidebarCompact, sidebarCompact } from "#lib/storage.js";
    import { cn, type WithElementRef } from "#lib/utils.js";
    import { setSidebar } from "./context.svelte.js";
    import type { HTMLAttributes } from "svelte/elements";

    let {
        ref = $bindable(null),
        open = $bindable(!sidebarCompact()),
        onOpenChange = () => {},
        class: className,
        children,
        ...restProps
    }: WithElementRef<HTMLAttributes<HTMLDivElement>> & {
        open?: boolean;
        onOpenChange?: (open: boolean) => void;
    } = $props();

    const sidebar = setSidebar({
        open: () => open,
        setOpen: (value: boolean) => {
            open = value;
            onOpenChange(value);
            rememberSidebarCompact(!value);
        },
    });
</script>

<svelte:window onkeydown={sidebar.handleShortcutKeydown} />

<Tooltip.Provider delayDuration={0}>
    <div
        data-slot="sidebar-wrapper"
        class={cn(
            "group/sidebar-wrapper flex min-h-svh w-full has-data-[variant=inset]:bg-sidebar",
            className,
        )}
        bind:this={ref}
        {...restProps}
    >
        {@render children?.()}
    </div>
</Tooltip.Provider>
