<script lang="ts">
    import { onMount } from "svelte";
    import { useStudio } from "#lib/state/context.ts";
    import Panel from "#lib/components/studio/panel.svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import type { Contact } from "./billing.ts";

    const studio = useStudio();
    const path = "/v1/billing/contact";
    let record = $state.raw<Contact>();
    let chosen = $state("");
    let saving = $state(false);
    let failure = $state("");
    let active = false;

    async function update(save = false) {
        if (saving) return;
        const epoch = studio.epoch;
        const workspace = studio.workspaceId;
        saving = true;
        failure = "";
        try {
            const next =
                save && record
                    ? await studio.post<Contact>(path, {
                          member: chosen || null,
                          expected_revision: record.revision,
                      })
                    : await studio.api<Contact>(path);
            if (
                !active ||
                epoch !== studio.epoch ||
                workspace !== studio.workspaceId
            )
                return;
            record = next;
            chosen = next.member ?? "";
            if (save)
                studio.notify(
                    next.member
                        ? "Billing contact saved."
                        : "Billing contact removed.",
                );
        } catch {
            if (!active) return;
            failure = save
                ? "Couldn’t confirm your change. Reload the contact before trying again."
                : "Couldn’t load the billing contact.";
            record = undefined;
        } finally {
            saving = false;
        }
    }
    onMount(() => {
        active = true;
        void update();
        return () => {
            active = false;
        };
    });
</script>

<Panel title="Workspace billing contact">
    {#if failure}
        <div class="flex flex-wrap items-center justify-between gap-3">
            <p role="alert">{failure}</p>
            <Button variant="outline" onclick={() => update()}>
                Reload contact
            </Button>
        </div>
    {:else if record}
        <div class="grid min-w-0 gap-3">
            <div
                class="flex min-w-0 flex-wrap items-center gap-2 max-[440px]:flex-col max-[440px]:items-stretch"
            >
                <select
                    class="h-9 max-w-full min-w-0 flex-1 truncate rounded-md border bg-background px-2 text-sm shadow-xs max-[440px]:flex-none sm:max-w-sm"
                    aria-label="Billing contact"
                    disabled={saving}
                    bind:value={chosen}
                >
                    <option value="">No contact assigned</option>
                    {#each Object.entries(record.admins) as [id, email] (id)}
                        <option value={id}>{email}</option>
                    {/each}
                </select>
                <Button
                    variant="outline"
                    disabled={saving || (record.member ?? "") === chosen}
                    onclick={() => update(true)}
                >
                    {saving
                        ? "Saving…"
                        : record.member && !chosen
                          ? "Remove contact"
                          : "Save contact"}
                </Button>
            </div>
            <p class="text-sm text-muted-foreground">
                Only workspace admins can see this contact. Saving won’t send
                email or change invoice delivery.
            </p>
        </div>
    {:else}
        <p role="status">Loading contact…</p>
    {/if}
</Panel>
