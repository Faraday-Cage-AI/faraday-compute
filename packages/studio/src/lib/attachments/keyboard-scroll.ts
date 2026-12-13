import type { Attachment } from "svelte/attachments";

const scrolls = (overflow: string) =>
    overflow === "auto" || overflow === "scroll";

/**
 * Puts a scroll container in the tab order while its content overflows, so it can be
 * scrolled from the keyboard, and takes it out again once the content fits.
 */
export const keyboardScroll: Attachment<HTMLElement> = (element) => {
    const update = () => {
        const style = getComputedStyle(element);
        const overflows =
            (scrolls(style.overflowX) &&
                element.scrollWidth > element.clientWidth) ||
            (scrolls(style.overflowY) &&
                element.scrollHeight > element.clientHeight);
        if (overflows) element.tabIndex = 0;
        else element.removeAttribute("tabindex");
    };
    const resized = new ResizeObserver(update);
    const changed = new MutationObserver(update);
    resized.observe(element);
    changed.observe(element, {
        characterData: true,
        childList: true,
        subtree: true,
    });
    update();
    return () => {
        resized.disconnect();
        changed.disconnect();
    };
};
