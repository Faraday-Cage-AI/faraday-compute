<!--
    @component
    The page's search input, bound to `studio.filter`. The shell clears the filter on
    navigation.
-->
<script lang="ts">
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
<Input
    {id}
    type="search"
    {placeholder}
    class={className}
    bind:value={studio.filter}
/>
