<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        shareField,
        shareLink,
        usd,
        when,
        type Shares,
        type Records,
        type HistoryEntry,
        type Permission,
        type OwnerRecord,
    } from "./sharing.ts";
    import type { TrainedModel } from "./types.ts";
    const { model, current }: { model: TrainedModel; current: () => boolean } =
        $props();
    const studio = useStudio();
    let alive = true;
    onDestroy(() => {
        alive = false;
    });
    const active = () =>
        alive &&
        current() &&
        studio.workspaceId === "home" &&
        studio.workspace?.workspace_role === "admin";
    const path = $derived(`/v1/managed-runs/${model.id}/shares`);
    const enabled = $derived(
        model.access.allowed &&
            model.artifact_sha256 &&
            model.evaluation?.gate_passed,
    );
    let opened = $state(false),
        busy = $state(false),
        message = $state(""),
        error = $state("");
    let data = $state.raw<Shares>(),
        history = $state.raw<Records<HistoryEntry>>(),
        inspected = $state(""),
        confirming = $state("");
    let workspace = $state(""),
        hours = $state(24),
        allowance = $state<number>();
    let permissions = $state<Permission[]>(["inspect"]);
    const paid = $derived(permissions.some((p) => p !== "inspect"));
    const target = $derived(data?.targets.find((t) => t.id === workspace));
    const valid = $derived(
        enabled &&
            target &&
            permissions.length > 0 &&
            (!paid ||
                (allowance && allowance > 0 && model.phase === "stopped")),
    );
    const admin = (id: string) => "/v1/checkpoint-grants/" + id;
    async function run(work: () => Promise<void>) {
        if (busy || !active()) return;
        busy = true;
        message = error = "";
        try {
            await work();
        } catch (e) {
            if (active())
                error =
                    e instanceof Error
                        ? e.message
                        : "Could not verify access. Refresh before trying again.";
        } finally {
            busy = false;
        }
    }
    async function load(more = false) {
        const next = await studio.api<Shares>(
            path +
                (more && data?.next_before
                    ? "?before=" + data.next_before
                    : ""),
        );
        if (!active()) return;
        data =
            more && data
                ? { ...next, items: [...data.items, ...next.items] }
                : next;
        confirming = inspected = "";
        history = undefined;
        if (!data.targets.some((row) => row.id === workspace)) workspace = "";
    }
    function create() {
        if (!valid || !target) return;
        const spec = {
            id: crypto.randomUUID(),
            workspace: target.id,
            artifact_sha256: model.artifact_sha256,
            permissions: [...permissions],
            expires_at: Math.floor(Date.now() / 1000) + hours * 3600,
            allowance_usd: paid ? String(allowance) : "0",
        };
        void run(async () => {
            await studio.post(path, spec);
            if (!active()) return;
            permissions = ["inspect"];
            allowance = undefined;
            workspace = "";
            data = undefined;
            message = "Access granted. Send the link to project members.";
            await load();
        });
    }
    function revoke(row: OwnerRecord) {
        void run(async () => {
            await studio.api(admin(row.id), { method: "DELETE" });
            if (!active()) return;
            message = "Access revoked. Any active session was asked to stop.";
            data = undefined;
            await load();
        });
    }
    function events(id: string, more = false) {
        void run(async () => {
            const page = await studio.api<Records<HistoryEntry>>(
                admin(id) +
                    "/history" +
                    (more && history?.next_before
                        ? "?before=" + history.next_before
                        : ""),
            );
            if (!active()) return;
            history =
                more && history
                    ? { ...page, items: [...history.items, ...page.items] }
                    : page;
            inspected = id;
        });
    }
    function copy(row: OwnerRecord) {
        void run(async () => {
            if (row.expires_at * 1000 <= Date.now())
                throw new Error("Link expired.");
            await navigator.clipboard.writeText(shareLink(row));
            if (active()) message = "Private link copied.";
        });
    }
</script>

<section
    class="grid min-w-0 gap-3 rounded-lg border p-3 text-sm"
    aria-label="Project access"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <Button
            variant="outline"
            aria-expanded={opened}
            disabled={busy}
            onclick={() => {
                opened = !opened;
                if (opened) {
                    data = undefined;
                    void run(() => load());
                }
            }}
        >
            {opened ? "Close sharing" : "Share privately"}
        </Button>
        {#if opened}<Button
                variant="ghost"
                disabled={busy}
                onclick={() => run(() => load())}
            >
                Refresh
            </Button>{/if}
    </div>
    {#if opened}
        {#if data}
            {#if !enabled}
                <p>
                    Sharing requires source access and a passing evaluation. You
                    can still revoke existing links.
                </p>
            {:else if !data.targets.length}
                <p>
                    Create a project workspace or ask for admin access in an
                    existing one.
                </p>
            {:else}
                <fieldset disabled={busy} class="grid min-w-0 gap-3">
                    <label class="grid gap-1">
                        Project workspace
                        <select class={shareField} bind:value={workspace}>
                            <option value="">Choose a workspace</option>
                            {#each data.targets as option (option.id)}<option
                                    value={option.id}
                                >
                                    {option.name}
                                </option>{/each}
                        </select>
                    </label>
                    <p class="text-muted-foreground">
                        Current and future members must sign in. The weights
                        stay in Home.
                    </p>
                    <div class="flex flex-wrap gap-4">
                        <label>
                            <input
                                type="checkbox"
                                bind:group={permissions}
                                value="inspect"
                            /> Inspect
                        </label>
                        <label>
                            <input
                                type="checkbox"
                                bind:group={permissions}
                                value="evaluate"
                                disabled={model.phase !== "stopped"}
                            /> Evaluate
                        </label>
                        <label>
                            <input
                                type="checkbox"
                                bind:group={permissions}
                                value="serve"
                                disabled={model.phase !== "stopped"}
                            /> Serve
                        </label>
                    </div>
                    {#if paid}
                        <label class="grid gap-1">
                            Total allowance (USD)
                            <input
                                type="number"
                                step="0.000001"
                                min="0.000001"
                                class={shareField}
                                bind:value={allowance}
                            />
                        </label>
                        <p class="text-muted-foreground">
                            Project operators and admins can spend from Home.
                            Each launch uses its full estimate against this
                            link, even if stopped early.
                        </p>
                    {:else if model.phase !== "stopped"}
                        <p class="text-muted-foreground">
                            Stop the original run before sharing evaluation or
                            serving.
                        </p>
                    {/if}
                    {#if model.source.evidence_kind === "customer" && target}
                        <p class="break-all">
                            Each source must allow {target.id}.
                        </p>
                    {/if}
                    <label class="grid gap-1">
                        Expires in
                        <select class={shareField} bind:value={hours}>
                            <option value={1}>1 hour</option><option value={24}>
                                24 hours
                            </option><option value={168}>7 days</option>
                        </select>
                    </label>
                    <Button disabled={busy || !valid} onclick={create}>
                        {paid ? "Grant paid access" : "Grant access"}
                    </Button>
                </fieldset>
            {/if}
        {/if}
        {#if error}<p role="alert" class="text-destructive">{error}</p>{/if}
        <p role="status">{busy ? "Checking access…" : message}</p>
        {#each data?.items ?? [] as row (row.id)}
            <article class="grid min-w-0 gap-2 border-t pt-3">
                <strong class="break-words">{row.target_name}</strong>
                <p>
                    {row.permissions.join(" · ")}{#if +row.allowance_usd > 0}
                        · {usd(row.remaining_usd)} of {usd(row.allowance_usd)} left{/if}
                </p>
                <p class="text-xs break-words text-muted-foreground">
                    Home · Run {row.run_id.slice(0, 8)} · Granted by {row.grantor.slice(
                        0,
                        8,
                    )}
                </p>
                {#if row.revoked_at}<p>Revoked {when(row.revoked_at)}</p>
                {:else if row.expires_at * 1000 <= Date.now()}<p>
                        Expired {when(row.expires_at)}
                    </p>
                {:else}
                    <p>Expires {when(row.expires_at)}</p>
                    <input
                        aria-label="Private link"
                        class={shareField}
                        readonly
                        value={shareLink(row)}
                        onclick={(e) => e.currentTarget.select()}
                    />
                    <div class="flex flex-wrap gap-2">
                        <Button
                            variant="outline"
                            disabled={busy}
                            onclick={() => copy(row)}
                        >
                            Copy link
                        </Button>
                        {#if confirming === row.id}
                            <Button
                                variant="destructive"
                                disabled={busy}
                                onclick={() => revoke(row)}
                            >
                                Revoke and stop
                            </Button>
                            <Button
                                variant="ghost"
                                disabled={busy}
                                onclick={() => (confirming = "")}
                            >
                                Cancel
                            </Button>
                        {:else}
                            <Button
                                variant="ghost"
                                disabled={busy}
                                onclick={() => (confirming = row.id)}
                            >
                                Revoke
                            </Button>
                        {/if}
                    </div>
                {/if}
                <Button
                    variant="outline"
                    disabled={busy}
                    onclick={() => events(row.id)}
                >
                    Access history
                </Button>
                {#if history && inspected === row.id}
                    <ol class="grid gap-2 text-xs">
                        {#each history.items as event (event.seq)}
                            <li class="break-words">
                                {when(event.at)} · {event.action} · {event.member.slice(
                                    0,
                                    8,
                                )}{#if event.session_id}
                                    · Run {event.session_id.slice(
                                        0,
                                        8,
                                    )}{/if}{#if event.committed_micro}
                                    · {usd(
                                        String(event.committed_micro / 1e6),
                                    )}{/if}
                            </li>
                        {/each}
                    </ol>
                    {#if history.next_before}<Button
                            variant="ghost"
                            disabled={busy}
                            onclick={() => events(row.id, true)}
                        >
                            Earlier activity
                        </Button>{/if}
                {/if}
            </article>
        {/each}
        {#if data?.next_before}<Button
                variant="outline"
                disabled={busy}
                onclick={() => run(() => load(true))}
            >
                Older links
            </Button>{/if}
    {/if}
</section>
