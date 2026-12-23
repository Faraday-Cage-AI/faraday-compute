import { untrack } from "svelte";
import { replaceState } from "$app/navigation";
import { page } from "$app/state";
import { rememberWorkspace } from "#lib/storage.ts";

// Only consume a link after its authorized workspace loads. Invitations and
// shared checkpoints have their own URL and must stay shareable as issued.
export function rememberLinkedWorkspace(id: string) {
    // Shallow navigation updates the address bar while page.url still
    // refers to the original page. Read the current address on each visit.
    const target = new URL(location.href);
    if (
        target.searchParams.has("checkpoint") ||
        target.searchParams.has("invite")
    )
        return;
    const ids = target.searchParams.getAll("workspace");
    if (ids.length > 1) return;
    const review = target.hash.startsWith("#review=");
    // A review is only valid with its original workspace. Retain both on
    // reload, and drop the fragment instead of rebinding it on a switch.
    if (review && ids[0] !== id) target.hash = "";
    if (rememberWorkspace(id)) {
        if (review && ids[0] === id) return;
        if (!ids.length && !review) return;
        target.searchParams.delete("workspace");
    } else {
        // With storage disabled, keep the active project across page changes
        // and manual switches so a reload cannot silently return to Home.
        if (ids[0] === id) return;
        target.searchParams.set("workspace", id);
    }
    const state = untrack(() => page.state);
    // eslint-disable-next-line svelte/no-navigation-without-resolve -- same page, sync the workspace parameter.
    replaceState(target, state);
}
