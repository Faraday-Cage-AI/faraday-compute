<!--
    @component
    The page's search input, bound to `studio.filter`. The shell clears the filter on
    navigation.
-->
<script lang="ts">
    import Search from "@lucide/svelte/icons/search";
    import { cn } from "#lib/utils.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { useStudio } from "#lib/state/context.ts";

    interface Props {
        /** Placeholder, also used as the input's visually hidden label. */
        placeholder: string;
        class?: string;
    }

    let { placeholder, class: className }: Props = $props();

    const studio = useStudio();
    const id = $props.id();
</script>

<label class="sr-only" for={id}>{placeholder}</label>
<div class={cn("relative min-w-0", className)}>
    <Search
        class="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted-foreground"
    />
    <Input
        {id}
        type="search"
        {placeholder}
        class="bg-card pl-9"
        bind:value={studio.filter}
    />
</div>
