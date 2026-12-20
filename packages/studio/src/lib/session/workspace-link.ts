import { onMount } from "svelte";
import { replaceState } from "$app/navigation";
import { page } from "$app/state";
import type { Studio } from "#lib/state/studio.svelte.ts";
import { currentWorkspace, rememberWorkspace } from "#lib/storage.ts";

// Only consume a budget alert or portal return after its workspace loads.
// Keep the link usable on reload if the browser blocks tab storage.
export function rememberLinkedWorkspace(studio: Studio) {
    onMount(() => {
        if (!studio.session || !location.search) return;
        const target = new URL(location.href);
        const ids = target.searchParams.getAll("workspace");
        if (ids.length !== 1 || studio.invitation) return;
        const id = studio.workspaceId;
        rememberWorkspace(id);
        if (currentWorkspace() === id) target.searchParams.delete("workspace");
        // A manual workspace switch remounts the page. Don't let a reload
        // take the admin back to the first workspace when storage is blocked.
        else if (ids[0] !== id) target.searchParams.set("workspace", id);
        else return;
        // eslint-disable-next-line svelte/no-navigation-without-resolve -- same page, sync the workspace parameter.
        replaceState(target, page.state);
    });
}
