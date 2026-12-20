<script lang="ts">
    import * as Dialog from "#lib/components/ui/dialog/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import type { PageId } from "#lib/state/types.ts";
    import DetailBody from "./detail-body.svelte";
    import { focusMain } from "./focus.ts";
    import { detailViews, type DetailViewLoader } from "./detail-views.ts";

    let { views = detailViews }: { views?: Record<string, DetailViewLoader> } =
        $props();

    const studio = useStudio();
    let openedOn: PageId | undefined;

    function closed(event: Event) {
        // Navigating closes the view; focus then stays on the new page's main content.
        if (studio.page === openedOn) return;
        event.preventDefault();
        focusMain();
    }
</script>

<Dialog.Root
    bind:open={
        () => studio.detail !== null,
        (open) => {
            if (!open) studio.closeDetail();
        }
    }
>
    <!-- The title disappears before the closing animation finishes. -->
    <Dialog.Content
        inert={!studio.detail}
        onOpenAutoFocus={() => (openedOn = studio.page)}
        onCloseAutoFocus={closed}
        data-covered={studio.form ? "true" : undefined}
        class="max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] grid-rows-[auto_minmax(0,1fr)] gap-4 overflow-hidden data-[covered=true]:invisible sm:max-w-3xl"
    >
        {#if studio.detail}
            {@const detail = studio.detail}
            <Dialog.Header class="pr-8">
                {#if detail.label}
                    <p class="text-xs font-medium text-muted-foreground">
                        {detail.label}
                    </p>
                {/if}
                <Dialog.Title class="text-2xl">{detail.title}</Dialog.Title>
            </Dialog.Header>
            {#key detail.key}
                <div
                    class="studio-detail-body min-h-0 min-w-0 scroll-pb-16 overflow-y-auto overscroll-contain px-1"
                >
                    <DetailBody {detail} loader={views[detail.view]} />
                </div>
            {/key}
        {/if}
    </Dialog.Content>
</Dialog.Root>
