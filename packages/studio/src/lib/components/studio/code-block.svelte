<!--
    @component
    Preformatted code, commands or JSON on a muted background. Long text scrolls inside
    the block, which then joins the tab order so it can be scrolled from the keyboard.
-->
<script lang="ts">
    import { keyboardScroll } from "#lib/attachments/keyboard-scroll.ts";
    import { cn } from "#lib/utils.js";

    interface Props {
        code: string;
        /** Layout classes, such as a maximum height or wrapping. */
        class?: string;
    }

    let { code, class: className }: Props = $props();
</script>

<pre
    {@attach keyboardScroll}
    class={cn(
        "overflow-auto rounded-md bg-muted p-3 font-mono text-xs outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50",
        className,
    )}>{code}</pre>
