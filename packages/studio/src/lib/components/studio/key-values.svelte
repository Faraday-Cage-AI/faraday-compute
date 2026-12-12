<!--
    @component
    A description list. Pass `entries` for plain values (empty ones show "—"), `children`
    of KeyValue items for badges and links, or both; entries come first.
-->
<script lang="ts">
    import type { Snippet } from "svelte";
    import KeyValue from "#lib/components/studio/key-value.svelte";
    import { cn } from "#lib/utils.js";

    interface Props {
        entries?: readonly (readonly [
            label: string,
            value: string | number | null | undefined,
        ])[];
        class?: string;
        children?: Snippet;
    }

    let { entries = [], class: className, children }: Props = $props();
</script>

<dl
    class={cn(
        "grid grid-cols-[minmax(6rem,max-content)_minmax(0,1fr)] gap-x-4 gap-y-2 text-sm",
        className,
    )}
>
    {#each entries as [label, value], index (index)}
        <KeyValue {label} {value} />
    {/each}
    {@render children?.()}
</dl>
