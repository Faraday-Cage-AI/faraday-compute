<!--
    @component
    Connected pages own their title. Overview and the signed-out shell use the top bar.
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
    <div
        class="flex flex-wrap items-center justify-between gap-x-6 gap-y-4 pb-1 sm:pb-2"
    >
        <div class="min-w-0 flex-1 basis-[15rem]">
            <h1 class="studio-title">{title}</h1>
            {#if description}
                <p class="mt-1.5 max-w-prose text-base text-muted-foreground">
                    {description}
                </p>
            {/if}
        </div>
        {#if actions}
            <div
                role="group"
                aria-label="{title} actions"
                class="studio-actions flex max-w-full flex-wrap items-center gap-2"
            >
                {@render actions()}
            </div>
        {/if}
    </div>
{/if}

<style>
    .studio-actions :global([data-slot="button"]),
    .studio-actions :global(a),
    .studio-actions :global([data-slot="dropdown-menu-trigger"]) {
        min-height: 2.65rem;
        padding-inline: 1rem;
        border-radius: 0.68rem;
    }
    @media (max-width: 40rem) {
        .studio-actions :global([data-slot="button"]),
        .studio-actions :global(a),
        .studio-actions :global([data-slot="dropdown-menu-trigger"]) {
            min-height: 2.85rem;
            padding-inline: 0.72rem;
        }
    }
</style>
