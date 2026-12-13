/** Moves keyboard and screen reader focus to the page's main landmark without scrolling. */
export function focusMain(): void {
    document.getElementById("main")?.focus({ preventScroll: true });
}
