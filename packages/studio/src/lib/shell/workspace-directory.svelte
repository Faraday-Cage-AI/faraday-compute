<script lang="ts">
    import { onMount, untrack } from "svelte";
    import { replaceState } from "$app/navigation";
    import { page } from "$app/state";
    import Check from "@lucide/svelte/icons/check";
    import Plus from "@lucide/svelte/icons/plus";
    import Users from "@lucide/svelte/icons/users";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import WorkspaceMembers from "./workspace-members.svelte";

    type Space = {
        id: string;
        name: string;
        role: "admin" | "operator" | "viewer";
        invitation: string | null;
        expires: number | null;
    };
    type Directory = {
        email: string | null;
        company_sign_in: boolean;
        can_create: boolean;
        workspaces: Space[];
    };
    const studio = useStudio();
    const epoch = untrack(() => studio.epoch);
    let data = $state<Directory>();
    let creating = $state(false);
    let name = $state("");
    let manage = $state<Space>();
    let busy = $state(false);
    let error = $state("");
    const url = "/v1/workspaces";
    const blocked = $derived(
        studio.writes > 0 ||
            studio.inference.pending ||
            studio.openForms > 0 ||
            !!studio.form,
    );
    const active = $derived(studio.workspace ? studio.workspaceId : "");
    const ordered = $derived(
        [...(data?.workspaces ?? [])].sort(
            (a, b) => Number(!!b.invitation) - Number(!!a.invitation),
        ),
    );
    const matched = $derived(
        !studio.invitation ||
            ordered.some((s) => s.invitation === studio.invitation),
    );

    async function action(fn: () => Promise<void>) {
        if (busy || studio.epoch !== epoch) return;
        busy = true;
        error = "";
        try {
            await fn();
        } catch (e) {
            error =
                e instanceof Error ? e.message : "Couldn’t update workspaces.";
        } finally {
            busy = false;
        }
    }
    async function load() {
        data = await studio.api<Directory>(url);
    }
    onMount(() => {
        void action(load);
    });
    async function enter(id: string) {
        if (studio.epoch !== epoch) return;
        if (studio.invitation && page.url.searchParams.has("invite")) {
            const target = new URL(page.url.href);
            target.searchParams.delete("invite");
            // eslint-disable-next-line svelte/no-navigation-without-resolve -- same resolved page, only remove the invite query.
            replaceState(target, page.state);
        }
        await studio.switchWorkspace(id);
    }
    async function select(space: Space) {
        if (space.invitation)
            await studio.post(
                url +
                    "/" +
                    space.id +
                    "/invitations/" +
                    space.invitation +
                    "/accept",
            );
        await enter(space.id);
    }
    async function create() {
        if (!name.trim() || blocked) return;
        const space = await studio.post<{ id: string }>(url, {
            name: name.trim(),
        });
        await enter(space.id);
    }
</script>

{#if manage && data}
    <WorkspaceMembers
        space={manage}
        company={data.company_sign_in}
        email={data.email}
        back={() => {
            manage = undefined;
            void action(load);
        }}
    />
{:else}
    <div class="space-y-4 text-sm">
        {#if data?.email}<p class="truncate text-xs text-muted-foreground">
                Signed in as {data.email}
            </p>{/if}
        {#if !data && busy}<p role="status">Loading workspaces…</p>{/if}
        {#if data && !matched}
            <p role="status" class="rounded-lg bg-muted p-3">
                No pending invitation for this link. Check the email you signed
                in with, or open an existing workspace.
            </p>
        {/if}
        {#if data}
            <ul class="divide-y rounded-xl border">
                {#each ordered as space (space.id)}
                    {@const current = space.id === active}
                    <li class="flex flex-wrap items-center gap-2 p-3">
                        <div class="flex min-w-32 flex-1 items-center gap-3">
                            <div
                                class="grid size-9 shrink-0 place-items-center rounded-lg bg-muted font-medium uppercase"
                            >
                                {space.name[0]}
                            </div>
                            <div class="min-w-0">
                                <div
                                    class="flex items-center gap-1.5 font-medium"
                                >
                                    <span class="truncate" title={space.name}>
                                        {space.name}
                                    </span>
                                    {#if current}<Check
                                            class="size-4 shrink-0 text-primary"
                                        /><span class="sr-only">
                                            Current workspace
                                        </span>{/if}
                                </div>
                                <div class="text-xs text-muted-foreground">
                                    <span class="capitalize">{space.role}</span>
                                    {#if space.invitation && space.expires}
                                        · Invite expires {new Date(
                                            space.expires * 1000,
                                        ).toLocaleDateString()}{/if}
                                </div>
                            </div>
                        </div>
                        {#if !space.invitation && space.role === "admin"}
                            <Button
                                size="sm"
                                variant={current ? "outline" : "ghost"}
                                disabled={busy}
                                aria-label={(current
                                    ? "Manage access for "
                                    : "People in ") + space.name}
                                onclick={() => (manage = space)}
                            >
                                <Users class="size-4" />
                                {current ? "Manage access" : "People"}
                            </Button>
                        {/if}
                        {#if !current}
                            <Button
                                size="sm"
                                variant={space.invitation
                                    ? "default"
                                    : "outline"}
                                disabled={busy || blocked}
                                aria-label={(space.invitation
                                    ? "Join "
                                    : "Open ") + space.name}
                                onclick={() => action(() => select(space))}
                            >
                                {space.invitation ? "Join" : "Open"}
                            </Button>
                        {/if}
                    </li>
                {/each}
            </ul>
            {#if blocked && !busy}<p role="status">
                    Finish the current form or request to switch.
                </p>{/if}
            {#if data.can_create}
                {#if creating}
                    <form
                        class="space-y-2"
                        onsubmit={(e) => {
                            e.preventDefault();
                            void action(create);
                        }}
                    >
                        <label class="font-medium" for="new-workspace">
                            Workspace name
                        </label>
                        <Input
                            id="new-workspace"
                            required
                            maxlength={48}
                            placeholder="Document review"
                            disabled={busy}
                            bind:value={name}
                        />
                        <p class="text-xs text-muted-foreground">
                            Starts empty. Data, people and compute settings stay
                            separate.
                        </p>
                        <div class="flex justify-end gap-2 pt-2">
                            <Button
                                type="button"
                                variant="ghost"
                                size="sm"
                                disabled={busy}
                                onclick={() => (creating = false)}
                            >
                                Cancel
                            </Button>
                            <Button
                                type="submit"
                                size="sm"
                                disabled={busy || blocked || !name.trim()}
                            >
                                Create and open
                            </Button>
                        </div>
                    </form>
                {:else}
                    <Button
                        variant="outline"
                        class="w-full"
                        disabled={busy || blocked}
                        onclick={() => (creating = true)}
                    >
                        <Plus class="size-4" />New workspace
                    </Button>
                {/if}
            {/if}
        {/if}
        {#if error}<p role="alert" class="text-destructive">{error}</p>
            <Button variant="outline" onclick={() => action(load)}>
                Reload list
            </Button>{/if}
    </div>
{/if}
