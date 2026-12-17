<!--
    @component
    The description and action row under a page's title. The page `<h1>` lives in the
    shell's top bar. Renders nothing when there is neither a description nor actions.
-->
<script lang="ts">
    import type { Snippet } from "svelte";

    interface Props {
        /** The page title, used to label the action group. */
        title: string;
        description?: string;
        /** Page-level buttons, placed in a group labelled "<title> actions". */
        actions?: Snippet;
    }

    let { title, description, actions }: Props = $props();
</script>

{#if description || actions}
    <div class="flex flex-wrap items-center justify-between gap-3">
        {#if description}
            <p class="max-w-prose text-[1.02rem] text-muted-foreground">
                {description}
            </p>
        {/if}
        {#if actions}
            <div
                role="group"
                aria-label="{title} actions"
                class="flex flex-wrap items-center gap-2"
            >
                {@render actions()}
            </div>
        {/if}
    </div>
{/if}
