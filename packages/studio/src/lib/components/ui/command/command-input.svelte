<script lang="ts">
    import { Command as CommandPrimitive } from "bits-ui";
    import * as InputGroup from "#lib/components/ui/input-group/index.js";
    import SearchIcon from "@lucide/svelte/icons/search";
    import { cn } from "#lib/utils.js";

    let {
        ref = $bindable(null),
        class: className,
        value = $bindable(""),
        ...restProps
    }: CommandPrimitive.InputProps = $props();
</script>

<div data-slot="command-input-wrapper" class="min-w-0 flex-1">
    <InputGroup.Root
        class="h-16! border-none bg-transparent shadow-none! ring-0!"
    >
        <CommandPrimitive.Input
            {value}
            data-slot="command-input"
            class={cn(
                "w-full text-[16px] outline-hidden disabled:cursor-not-allowed disabled:opacity-50 md:text-[1.16rem]",
                className,
            )}
            {...restProps}
        >
            {#snippet child({ props })}
                <InputGroup.Input {...props} bind:value bind:ref />
            {/snippet}
        </CommandPrimitive.Input>
        <InputGroup.Addon>
            <SearchIcon class="size-5 shrink-0" />
        </InputGroup.Addon>
    </InputGroup.Root>
</div>
