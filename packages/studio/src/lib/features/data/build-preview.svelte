<!--
    @component
    The first records of the build form's first selected source, behind a disclosure.
    Renders nothing until the preview has loaded.
-->
<script lang="ts">
    import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
    import { buttonVariants } from "#lib/components/ui/button/index.js";
    import * as Collapsible from "#lib/components/ui/collapsible/index.js";
    import { cn } from "#lib/utils.js";
    import type { BuildPreviewState } from "./build-preview.ts";
    import PreviewTable from "./preview-table.svelte";

    let { preview }: { preview: BuildPreviewState } = $props();
</script>

{#if preview.status === "ready" && preview.first}
    <Collapsible.Root>
        <Collapsible.Trigger
            class={cn(
                buttonVariants({ variant: "ghost", size: "sm" }),
                "group/preview -ml-2.5",
            )}
        >
            <ChevronRightIcon
                data-icon="inline-start"
                class="transition-transform group-data-[state=open]/preview:rotate-90"
            />
            Preview first records
        </Collapsible.Trigger>
        <Collapsible.Content>
            <div class="pt-2">
                <PreviewTable preview={preview.first} />
            </div>
        </Collapsible.Content>
    </Collapsible.Root>
{/if}
