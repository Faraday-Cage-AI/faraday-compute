<!--
    @component
    A button that runs an action against the workspace, as every Studio action button
    does: it first checks the connection with `studio.requireConnection`, stays disabled
    until the action settles and shows a failure as an error notice.
-->
<script lang="ts">
    import {
        Button,
        type ButtonProps,
    } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";

    type Props = Omit<ButtonProps, "onclick" | "href"> & {
        /** Runs on click. A rejection becomes an error notice. */
        action: (event: MouseEvent) => unknown;
        /** False for actions that send no request, such as opening help. */
        requiresConnection?: boolean;
    };

    let {
        action,
        requiresConnection = true,
        disabled = false,
        children,
        ...rest
    }: Props = $props();

    const studio = useStudio();
    let busy = $state(false);

    async function run(event: MouseEvent) {
        if (busy) return;
        if (requiresConnection && !studio.requireConnection()) return;
        busy = true;
        try {
            await action(event);
        } catch (error) {
            studio.notify(
                error instanceof Error ? error.message : String(error),
                true,
            );
        } finally {
            busy = false;
        }
    }
</script>

<Button
    {...rest}
    disabled={disabled || busy}
    aria-busy={busy || undefined}
    onclick={run}
>
    {@render children?.()}
</Button>
