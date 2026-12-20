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
        /** Filters move below the title on narrow pages. */
        filters?: Snippet;
    }

    let { title, description, actions, filters }: Props = $props();
</script>

{#if description || actions || filters}
    <div
        class="flex flex-wrap items-center justify-between gap-x-5 gap-y-3 pb-1"
    >
        <div class={["min-w-0 flex-1", !filters && "basis-[12rem]"]}>
            <h1 class="studio-title">{title}</h1>
            {#if description}
                <p
                    class="mt-1.5 max-w-prose text-base [overflow-wrap:anywhere] text-muted-foreground"
                >
                    {description}
                </p>
            {/if}
        </div>
        {#if filters}
            <div
                class="order-last w-full lg:order-none lg:w-auto lg:border-r lg:pr-4"
            >
                {@render filters()}
            </div>
        {/if}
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
        min-height: 2.3rem;
        padding-inline: 0.82rem;
        border-radius: 0.46rem;
    }
    .studio-actions :global([data-slot="button"]:not(:focus-visible)) {
        box-shadow: none;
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
