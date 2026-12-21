<script lang="ts">
    import { onMount } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        shareField,
        when,
        usd,
        type Shared,
        type Session,
        type Action,
        type Plan,
        type Quote,
    } from "./sharing.ts";

    const { id, workspace }: { id: string; workspace: string } = $props();
    const studio = useStudio();
    const path = $derived("/v1/shared-checkpoints/" + id);
    let info = $state.raw<Shared>(),
        quote = $state.raw<Quote>();
    let action = $state<Action>("evaluate"),
        seconds = $state<number>(600),
        requests = $state<number>(1);
    let prompt = $state(""),
        answer = $state(""),
        error = $state(""),
        problem = $state("");
    let busy = $state(false),
        reading = $state(false);
    let active = false,
        accessVersion = 0,
        readVersion = 0;
    let expiry: ReturnType<typeof setTimeout> | undefined;
    const session = $derived(info?.session);
    const tokens = $derived(Math.min(128, session?.max_output_tokens ?? 1));
    const current = () =>
        active && studio.connected && studio.workspaceId === workspace;
    const allowed = $derived(
        info?.can_run && info.permissions.some((p) => p !== "inspect"),
    );
    const closed = "Access ended. Ask the owner for a new link.";
    function clear(reason: string) {
        accessVersion++;
        readVersion++;
        clearTimeout(expiry);
        info = quote = undefined;
        prompt = answer = problem = "";
        error = reason;
        busy = reading = false;
    }
    function scheduleExpiry(at: number) {
        clearTimeout(expiry);
        const remaining = at * 1000 - Date.now();
        if (remaining <= 0) {
            clear(closed);
            return;
        }
        expiry = setTimeout(
            () => scheduleExpiry(at),
            Math.min(remaining, 86400000),
        );
    }
    async function refresh() {
        if (!current()) return;
        const version = ++readVersion;
        reading = true;
        try {
            const next = await studio.api<Shared>(path, { timeoutMs: 10000 });
            if (!current() || version !== readVersion) return;
            if (
                next.id !== id ||
                next.workspace !== workspace ||
                !Number.isSafeInteger(next.expires_at)
            ) {
                clear("Check the original project link.");
                return;
            }
            if (
                info &&
                (info.session?.id !== next.session?.id ||
                    info.session?.phase !== next.session?.phase ||
                    info.session?.stop_requested !==
                        next.session?.stop_requested ||
                    info.remaining_usd !== next.remaining_usd ||
                    info.can_run !== next.can_run)
            ) {
                quote = undefined;
                prompt = answer = "";
            }
            if (!next.permissions.includes(action))
                action = next.permissions.includes("evaluate")
                    ? "evaluate"
                    : "serve";
            info = next;
            error = "";
            scheduleExpiry(next.expires_at);
        } catch (e) {
            if (current() && version === readVersion)
                clear(
                    e instanceof Error
                        ? e.message
                        : "Could not check access. Try again.",
                );
        } finally {
            if (version === readVersion) reading = false;
        }
    }

    onMount(() => {
        active = true;
        void refresh();
        const timer = setInterval(() => {
            if (!reading && !document.hidden && info) void refresh();
        }, 5000);
        const hide = () => clear("Reopen this tab to check access.");
        const show = () => {
            if (document.hidden) hide();
            else void refresh();
        };
        const offline = () => clear("Reconnect and refresh to check access.");
        window.addEventListener("pagehide", hide);
        window.addEventListener("pageshow", show);
        document.addEventListener("visibilitychange", show);
        window.addEventListener("offline", offline);
        return () => {
            active = false;
            clearInterval(timer);
            clearTimeout(expiry);
            document.removeEventListener("visibilitychange", show);
            window.removeEventListener("pagehide", hide);
            window.removeEventListener("pageshow", show);
            window.removeEventListener("offline", offline);
        };
    });

    async function submit(operation: "preview" | "launch" | "stop" | "prompt") {
        if (!current() || !info || !allowed || busy) return;
        if (info.expires_at * 1000 <= Date.now()) {
            clear(closed);
            return;
        }
        const version = accessVersion;
        const prior = quote;
        const run = session?.id;
        const valid = () => current() && version === accessVersion;
        const plan: Plan = {
            id: prior?.id ?? crypto.randomUUID(),
            action,
            seconds,
            requests: action === "serve" ? requests : 0,
        };
        busy = true;
        problem = answer = "";
        quote = undefined;
        try {
            if (operation === "preview") {
                const result = await studio.post<Quote>(
                    path + "/preview",
                    plan,
                );
                if (
                    valid() &&
                    result.grant_id === id &&
                    result.action === plan.action &&
                    result.seconds === plan.seconds &&
                    result.requests === plan.requests &&
                    result.remaining_usd === info?.remaining_usd
                )
                    quote = result;
            } else if (operation === "launch") {
                if (
                    !prior ||
                    prior.action !== action ||
                    prior.seconds !== seconds ||
                    prior.requests !== plan.requests ||
                    prior.remaining_usd !== info.remaining_usd
                )
                    return;
                await studio.post<Session>(path + "/sessions", {
                    ...plan,
                    approval_sha256: prior.approval_sha256,
                });
            } else if (run) {
                const url = path + "/sessions/" + run;
                if (operation === "stop") await studio.post(url + "/stop");
                else {
                    const response = await studio.post<{ answer: string }>(
                        url + "/prompt",
                        { id: crypto.randomUUID(), prompt, max_tokens: tokens },
                    );
                    if (
                        valid() &&
                        info?.session?.id === run &&
                        info.session.phase === "serving" &&
                        !info.session.stop_requested
                    )
                        answer = response.answer;
                }
            }
        } catch (e) {
            if (valid())
                problem =
                    e instanceof Error
                        ? e.message
                        : "Check the session before trying again.";
        } finally {
            if (valid()) await refresh();
            if (valid()) busy = false;
        }
    }
</script>

<div class="mx-auto grid w-full max-w-2xl min-w-0 gap-4 text-sm">
    <div class="flex flex-wrap items-center justify-between gap-2">
        <h1 class="text-xl font-semibold">Shared checkpoint</h1>
        <Button
            variant="outline"
            disabled={busy || reading}
            onclick={() => refresh()}
        >
            Refresh
        </Button>
    </div>
    {#if error}
        <p role="alert" class="rounded-lg border p-4">{error}</p>
    {:else if !info}
        <p role="status">Checking project access…</p>
    {:else}
        <section class="grid min-w-0 gap-2 rounded-lg border p-4">
            {#if info.checkpoint}
                {@const m = info.checkpoint}
                <h2 class="text-base font-medium break-words">{m.name}</h2>
                <p class="break-words">
                    {m.model} · {m.project} · Run {m.run_id.slice(0, 8)}
                </p>
                <p class="font-mono text-xs break-all text-muted-foreground">
                    SHA-256 {m.artifact_sha256}
                </p>
                {#if m.evaluation?.gate_passed}<p>
                        Passed the owner’s evaluation
                    </p>{/if}
            {/if}
            <p>
                {info.permissions.join(" · ")} · Expires {when(info.expires_at)}
            </p>
            {#if +info.allowance_usd > 0}
                <p>
                    Home covers up to {usd(info.remaining_usd)} more on this link.
                </p>
                {#if !info.can_run}<p>
                        Only project operators and admins can start a session.
                    </p>{/if}
            {/if}
        </section>
        {#if problem}<p role="alert" class="text-destructive">{problem}</p>{/if}
        {#if session}
            <section class="grid min-w-0 gap-3 rounded-lg border p-4">
                <div class="flex flex-wrap items-center justify-between gap-2">
                    <h2 class="font-medium">
                        {session.action === "evaluate"
                            ? "Evaluation"
                            : "Serving"} · {session.stop_requested &&
                        !session.finished
                            ? "Stopping"
                            : session.phase === "serving"
                              ? "Ready"
                              : session.phase}
                    </h2>
                    {#if !session.finished && !session.stop_requested}
                        <Button
                            variant="outline"
                            disabled={busy}
                            onclick={() => submit("stop")}
                        >
                            Stop session
                        </Button>
                    {/if}
                </div>
                {#if session.evaluation?.gate_passed !== undefined}
                    <p>
                        {session.evaluation.gate_passed
                            ? "Evaluation passed"
                            : "Evaluation failed"}{#if session.evaluation.score !== undefined}
                            · Score {session.evaluation.score}{/if}
                    </p>
                {/if}
                {#if session.action === "serve" && session.phase === "serving" && !session.stop_requested}
                    <label class="grid gap-1">
                        Test prompt
                        <textarea
                            class={shareField}
                            disabled={busy}
                            bind:value={prompt}
                            maxlength={8192}
                            oninput={() => (answer = "")}></textarea>
                    </label>
                    <Button
                        disabled={busy || !prompt.trim()}
                        onclick={() => submit("prompt")}
                    >
                        Send one request · {tokens}
                        {tokens === 1 ? "token" : "tokens"} max
                    </Button>
                    {#if answer}<p
                            role="status"
                            class="break-words whitespace-pre-wrap"
                        >
                            {answer}
                        </p>{/if}
                {/if}
            </section>
        {/if}
        {#if allowed && (!session || session.finished) && +info.remaining_usd > 0}
            <fieldset
                class="grid min-w-0 gap-3 rounded-lg border p-4"
                disabled={busy}
            >
                <label class="grid gap-1">
                    Session
                    <select
                        class={shareField}
                        bind:value={action}
                        onchange={() => (quote = undefined)}
                    >
                        {#if info.permissions.includes("evaluate")}<option
                                value="evaluate"
                            >
                                Evaluate on the owner’s test set
                            </option>{/if}
                        {#if info.permissions.includes("serve")}<option
                                value="serve"
                            >
                                Serve for inference
                            </option>{/if}
                    </select>
                </label>
                <div class="grid gap-3 sm:grid-cols-2">
                    <label class="grid min-w-0 gap-1">
                        Time limit (seconds)
                        <input
                            class={shareField}
                            type="number"
                            bind:value={seconds}
                            min="1"
                            max="86400"
                            oninput={() => (quote = undefined)}
                        />
                    </label>
                    {#if action === "serve"}
                        <label class="grid min-w-0 gap-1">
                            Request limit
                            <input
                                class={shareField}
                                type="number"
                                min="1"
                                max="9999"
                                bind:value={requests}
                                oninput={() => (quote = undefined)}
                            />
                        </label>
                    {/if}
                </div>
                {#if quote}
                    <p>
                        Compute {usd(quote.compute_usd)} · Requests {usd(
                            quote.requests_usd,
                        )}
                    </p>
                    <p class="text-muted-foreground">
                        Starting uses the full estimate against this link, even
                        if stopped early.
                    </p>
                    <Button disabled={busy} onclick={() => submit("launch")}>
                        Start {action === "serve" ? "serving" : "evaluation"} · {usd(
                            quote.total_usd,
                        )} max
                    </Button>
                {:else}
                    <Button
                        disabled={busy ||
                            !Number.isInteger(seconds) ||
                            seconds < 1 ||
                            seconds > 86400 ||
                            (action === "serve" &&
                                (!Number.isInteger(requests) ||
                                    requests < 1 ||
                                    requests > 9999))}
                        onclick={() => submit("preview")}
                    >
                        Review cost
                    </Button>
                {/if}
            </fieldset>
        {/if}
    {/if}
</div>
