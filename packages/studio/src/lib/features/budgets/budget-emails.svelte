<script lang="ts">
    import { onMount } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { watchBudget } from "./watch.ts";

    interface Preference {
        available: boolean;
        enabled: boolean;
        revision: number;
        last_status: "accepted" | "retrying" | "unconfirmed" | null;
        last_attempt_at: string | null;
    }

    let { hasLimit }: { hasLimit: boolean } = $props();
    const studio = useStudio();
    const path = "/v1/workspace-budget/email";
    let record = $state.raw<Preference>();
    let saving = $state(false);
    let error = $state("");
    let current = false;
    let request = 0;

    async function load(save = false) {
        if (saving) return;
        const epoch = studio.epoch;
        const space = studio.workspaceId;
        const valid = () =>
            current && epoch === studio.epoch && space === studio.workspaceId;
        request++;
        saving = true;
        error = "";
        try {
            const result =
                save && record
                    ? await studio.post<Preference>(path, {
                          enabled: !record.enabled,
                          expected_revision: record.revision,
                      })
                    : await studio.api<Preference>(path);
            if (!valid()) return;
            record = result;
            if (save)
                studio.notify(
                    result.enabled ? "Budget emails on." : "Budget emails off.",
                );
        } catch {
            if (!valid()) return;
            error = save
                ? "Couldn’t confirm the change. Check your email setting before retrying."
                : "Couldn’t load your budget email setting.";
            record = undefined;
        } finally {
            saving = false;
        }
    }

    onMount(() => {
        current = true;
        void load();
        return () => {
            current = false;
        };
    });

    const watching = $derived(!!record?.enabled && record.available && !saving);
    $effect(() => {
        if (!watching) return;
        return watchBudget(studio, "budget.email", async (tick) => {
            const id = request;
            const active = () =>
                current && tick.active && id === request && !saving;
            try {
                const next = await studio.api<Preference>(path, {
                    signal: tick.signal,
                });
                if (active()) record = next;
            } catch {
                if (!active()) return;
                error = "Couldn’t refresh your email setting.";
                record = undefined;
            }
        });
    });
</script>

<section
    aria-label="Budget alerts"
    class="grid min-w-0 gap-2 rounded-xl border bg-card p-5 text-sm shadow-xs sm:p-6"
>
    <h2 class="text-base font-semibold">Budget alerts</h2>
    <p>
        Studio warns you at 80% and when a workspace or project reaches its
        monthly limit.
    </p>
    {#if error}
        <div class="flex flex-wrap items-center justify-between gap-2">
            <p role="alert">{error}</p>
            <Button
                variant="outline"
                size="sm"
                disabled={saving}
                onclick={() => load()}
            >
                Reload setting
            </Button>
        </div>
    {:else if record}
        <div class="flex min-w-0 flex-wrap items-center justify-between gap-3">
            <p class="min-w-0 [overflow-wrap:anywhere] text-muted-foreground">
                {#if !record.available}
                    Email delivery is off. Your operator can enable it.
                {:else if record.enabled}
                    Alerts go to {studio.session?.email}, even when Studio is
                    closed.
                {:else}
                    Get these alerts at {studio.session?.email}, even when
                    Studio is closed.
                {/if}
            </p>
            {#if record.available || record.enabled}
                <Button
                    variant="outline"
                    size="sm"
                    disabled={saving}
                    onclick={() => load(true)}
                >
                    {record.enabled
                        ? "Turn off budget emails"
                        : "Turn on budget emails"}
                </Button>
            {/if}
        </div>
        {#if record.enabled && record.available}
            {#if !hasLimit}
                <p role="status">
                    Set a monthly budget to start receiving alerts.
                </p>
            {:else if record.last_attempt_at}
                <p role="status" class="text-xs text-muted-foreground">
                    {#if record.last_status === "accepted"}
                        Last alert accepted by the email provider
                    {:else if record.last_status === "retrying"}
                        Email failed. Studio will retry while the limit still
                        applies
                    {:else}
                        Last email unconfirmed. Studio won’t resend it
                        automatically
                    {/if}
                    · {new Date(record.last_attempt_at).toLocaleString()}
                </p>
            {/if}
        {/if}
    {:else}
        <p class="text-muted-foreground">Checking email availability…</p>
    {/if}
</section>
