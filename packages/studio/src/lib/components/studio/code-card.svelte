<!--
    @component
    A card with a code sample and a Copy button. Copying notifies `copied`, or the error
    when the clipboard refuses.
-->
<script lang="ts">
    import CopyIcon from "@lucide/svelte/icons/copy";
    import { Button } from "#lib/components/ui/button/index.js";
    import * as Card from "#lib/components/ui/card/index.js";
    import { useStudio } from "#lib/state/context.ts";

    interface Props {
        title: string;
        description?: string;
        code: string;
        /** Text of the copy button. */
        copyLabel?: string;
        /** Notice shown after copying. */
        copied?: string;
    }

    let {
        title,
        description,
        code,
        copyLabel = "Copy",
        copied = "Command copied.",
    }: Props = $props();

    const studio = useStudio();

    async function copy() {
        try {
            await navigator.clipboard.writeText(code);
            studio.notify(copied);
        } catch (error) {
            studio.notify(
                error instanceof Error ? error.message : String(error),
                true,
            );
        }
    }
</script>

<Card.Root size="sm" class="gap-3">
    <Card.Header>
        <Card.Title><h3>{title}</h3></Card.Title>
        {#if description}
            <Card.Description>{description}</Card.Description>
        {/if}
        <Card.Action>
            <Button
                variant="ghost"
                size="sm"
                aria-label="{copyLabel} {title}"
                onclick={copy}
            >
                <CopyIcon data-icon="inline-start" />
                {copyLabel}
            </Button>
        </Card.Action>
    </Card.Header>
    <Card.Content>
        <pre
            class="overflow-x-auto rounded-md bg-muted p-3 font-mono text-xs">{code}</pre>
    </Card.Content>
</Card.Root>
