<script lang="ts">
    import { onMount, untrack } from "svelte";
    import ArrowLeft from "@lucide/svelte/icons/arrow-left";
    import Link from "@lucide/svelte/icons/link";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Input } from "#lib/components/ui/input/index.js";
    import { NativeSelect } from "#lib/components/ui/native-select/index.js";
    import { useStudio } from "#lib/state/context.ts";

    const roles = {
        viewer: "Can read and download workspace data.",
        operator: "Can edit data, run training and use the workspace budget.",
        admin: "Can also invite people, change roles and issue credentials.",
    };
    type Role = keyof typeof roles;
    type Member = {
        id: string;
        email: string;
        role: Role;
        status: "active" | "pending" | "expired";
        protected: boolean;
        expires: number | null;
    };
    let {
        space,
        company,
        email,
        back,
    }: {
        space: { id: string; name: string };
        company: boolean;
        email: string | null;
        back: () => void;
    } = $props();
    const studio = useStudio();
    const epoch = untrack(() => studio.epoch);
    const base = $derived("/v1/workspaces/" + space.id);
    let people = $state<Member[]>([]);
    let address = $state("");
    let role = $state<Role>("viewer");
    let change = $state<{ person: Member; role?: Role }>();
    let busy = $state(false);
    let notice = $state("");
    let error = $state("");
    let copyFallback = $state("");

    async function update(fn?: () => Promise<string>) {
        if (busy || epoch !== studio.epoch) return;
        busy = true;
        error = notice = copyFallback = "";
        try {
            if (fn) notice = await fn();
            if (epoch !== studio.epoch) return;
            change = undefined;
            people = await studio.api<Member[]>(base + "/members");
        } catch (e) {
            error =
                e instanceof Error
                    ? e.message
                    : "Check the member list before trying again.";
        } finally {
            busy = false;
        }
    }
    onMount(() => {
        void update();
    });
    async function invite() {
        await studio.post(base + "/invitations", {
            email: address.trim(),
            role,
        });
        address = "";
        role = "viewer";
        return "Invite created. Copy the link or open an email draft.";
    }
    async function confirm() {
        if (!change) return "";
        const { person, role: next } = change;
        await studio.api(
            base + "/members/" + person.id,
            next
                ? { method: "PATCH", body: JSON.stringify({ role: next }) }
                : { method: "DELETE" },
        );
        return next
            ? "Role updated."
            : person.status === "active"
              ? "Workspace access removed."
              : "Invitation canceled.";
    }
    const link = (id: string) => location.origin + "/studio/?invite=" + id;
    async function copy(id: string) {
        copyFallback = notice = "";
        try {
            await navigator.clipboard.writeText(link(id));
            notice = "Invite link copied. Only the invited email can join.";
        } catch {
            copyFallback = link(id);
        }
    }
    function draft(person: Member) {
        return (
            "mailto:" +
            encodeURIComponent(person.email) +
            "?subject=" +
            encodeURIComponent("Join " + space.name + " in Faraday Studio") +
            "&body=" +
            encodeURIComponent(
                "Sign in with " +
                    person.email +
                    " to join " +
                    space.name +
                    " as " +
                    person.role +
                    ".\n\n" +
                    link(person.id),
            )
        );
    }
</script>

<div class="space-y-4 text-sm">
    <Button
        size="sm"
        variant="ghost"
        class="-ml-2 max-w-full"
        disabled={busy}
        onclick={back}
    >
        <ArrowLeft class="size-4" /><span class="truncate">{space.name}</span>
    </Button>
    {#if !company}
        <p class="rounded-lg bg-muted p-3">
            This server uses an operator token. Configure company sign-in to
            invite people. Keep the token private.
        </p>
    {:else if !change}
        <form
            class="space-y-2"
            onsubmit={(e) => {
                e.preventDefault();
                void update(invite);
            }}
        >
            <label class="font-medium" for="invite-address">
                Invite by email
            </label>
            <div class="flex flex-wrap gap-2">
                <Input
                    id="invite-address"
                    class="min-w-36 flex-1"
                    required
                    type="email"
                    disabled={busy}
                    maxlength={254}
                    bind:value={address}
                    placeholder="name@company.com"
                />
                <NativeSelect
                    aria-label="Invitation role"
                    bind:value={role}
                    disabled={busy}
                >
                    {#each Object.keys(roles) as entry (entry)}<option
                            value={entry}
                        >
                            {entry[0].toUpperCase() + entry.slice(1)}
                        </option>{/each}
                </NativeSelect>
                <Button type="submit" disabled={busy || !address.trim()}>
                    Create invite
                </Button>
            </div>
            <p class="text-xs text-muted-foreground">
                {roles[role]} Invitations expire in 7 days. Company sign-in must allow
                this email.
            </p>
        </form>
    {/if}
    {#if change}
        <div class="space-y-3 rounded-lg border p-3">
            <p class="font-medium break-all">
                {change.role
                    ? "Change " +
                      change.person.email +
                      " to " +
                      change.role +
                      "?"
                    : change.person.status === "active"
                      ? "Remove " +
                        change.person.email +
                        " from this workspace?"
                      : "Cancel the invitation for " +
                        change.person.email +
                        "?"}
            </p>
            <p class="text-muted-foreground">
                {change.role
                    ? roles[change.role]
                    : change.person.status === "active"
                      ? "Future Studio requests will lose access. Check separately issued application keys and chat access."
                      : "The link will stop working."}
            </p>
            <div class="flex justify-end gap-2">
                <Button
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    onclick={() => (change = undefined)}
                >
                    Back
                </Button>
                <Button
                    variant={change.role ? "default" : "destructive"}
                    size="sm"
                    disabled={busy}
                    onclick={() => update(confirm)}
                >
                    {change.role
                        ? "Change role"
                        : change.person.status === "active"
                          ? "Remove access"
                          : "Cancel invitation"}
                </Button>
            </div>
        </div>
    {/if}
    {#if notice}<p role="status" class="text-sm text-primary">{notice}</p>{/if}
    {#if copyFallback}<Input
            readonly
            value={copyFallback}
            aria-label="Invitation link"
            onfocus={(e) => e.currentTarget.select()}
        />{/if}
    {#if error}<p role="alert" class="text-destructive">{error}</p>
        <Button variant="outline" size="sm" onclick={() => update()}>
            Reload members
        </Button>{/if}
    {#if !change}
        <ul class="divide-y border-t" aria-label="Workspace members">
            {#each people as person (person.id)}
                <li class="flex flex-wrap items-center gap-2 py-3">
                    <div class="min-w-36 flex-1">
                        <p class="font-medium break-all">
                            {person.email}{person.email === email
                                ? " (you)"
                                : ""}
                        </p>
                        <p class="text-xs text-muted-foreground capitalize">
                            {person.role} · {person.protected
                                ? "Recovery admin"
                                : person.status}{person.status === "pending" &&
                            person.expires
                                ? " until " +
                                  new Date(
                                      person.expires * 1000,
                                  ).toLocaleDateString()
                                : ""}
                        </p>
                    </div>
                    {#if person.status === "pending"}
                        <Button
                            size="sm"
                            variant="outline"
                            disabled={busy}
                            onclick={() => copy(person.id)}
                        >
                            <Link class="size-3" />Copy link
                        </Button>
                        <!-- eslint-disable svelte/no-navigation-without-resolve -- external mailto draft -->
                        <a
                            href={draft(person)}
                            class="text-xs font-medium text-primary hover:underline"
                        >
                            Email draft
                        </a>
                        <!-- eslint-enable svelte/no-navigation-without-resolve -->
                    {/if}
                    {#if !person.protected && person.email !== email}
                        {#if person.status === "active"}
                            <NativeSelect
                                aria-label={"Role for " + person.email}
                                disabled={busy}
                                value={person.role}
                                onchange={(e) =>
                                    (change = {
                                        person,
                                        role: e.currentTarget.value as Role,
                                    })}
                            >
                                {#each Object.keys(roles) as entry (entry)}<option
                                        value={entry}
                                    >
                                        {entry[0].toUpperCase() +
                                            entry.slice(1)}
                                    </option>{/each}
                            </NativeSelect>
                        {/if}
                        <Button
                            size="sm"
                            variant="ghost"
                            disabled={busy}
                            aria-label={"Remove " + person.email}
                            onclick={() => (change = { person })}
                        >
                            {person.status === "pending" ? "Cancel" : "Remove"}
                        </Button>
                    {/if}
                </li>
            {/each}
        </ul>
    {/if}
</div>
