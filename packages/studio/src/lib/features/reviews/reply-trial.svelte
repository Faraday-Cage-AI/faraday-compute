<script lang="ts">
    import { onDestroy } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { Progress } from "#lib/components/ui/progress/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import { ApiError } from "#lib/api/errors.ts";
    import { usd } from "../chat/format.ts";
    import { comparisonProviders } from "../environments/comparisons/messages.ts";
    import { modelLabels } from "../inference/model-labels.ts";
    import type { Kind, Spec } from "./prompt-comparisons.ts";
    import {
        checkReceipt,
        checkTrial,
        matchesTrial,
        personal,
        trialCandidate,
        trialCapacity,
        trialProviders,
        trialBody,
        trialKeys,
        type Trial,
        type Receipt,
    } from "./reply-trials.ts";
    import TrialResults from "./trial-results.svelte";

    let {
        prompts,
        kind,
        back,
        context,
    }: {
        prompts: string[];
        kind: Kind;
        back: () => void;
        context: () => () => boolean;
    } = $props();
    const studio = useStudio();
    const labels = $derived(modelLabels(studio));
    const endpoints = $derived(studio.endpoints.filter(trialCandidate));
    const path = "/v1/data/reply-trials";
    let models = $state(["", ""]);
    const selected = $derived(
        models[0] !== models[1] &&
            models.every((name) =>
                endpoints.some(
                    (e) =>
                        e.config.name === name &&
                        trialCapacity(e, prompts.length),
                ),
            ),
    );
    let checking = $state(false);
    let notice = $state("");
    let quote = $state.raw<{
        plan: Trial;
        spec: Spec;
        current: () => boolean;
        headers: Record<string, string>;
    } | null>(null);
    const changed = $derived(
        !!quote &&
            (!quote.current() ||
                !matchesTrial(quote.plan, quote.spec, studio.endpoints)),
    );
    let keys = $state<Record<string, string>>({});
    let consent = $state(false);
    let running = $state(false);
    let stop = $state(false);
    let done = $state(false);
    let receipts = $state.raw<Receipt[]>([]);
    // A temporarily invalid quote must not regain consent on the next refresh.
    $effect(() => {
        if (quote && !running && !done && (changed || !selected)) {
            consent = false;
            keys = {};
        }
    });
    onDestroy(() => {
        keys = {};
        stop = true;
    });

    function edit() {
        if (running) return;
        keys = {};
        consent = false;
        quote = null;
        notice = "";
    }

    async function preview() {
        if (checking || !selected || !studio.requireConnection()) return;
        const current = context();
        if (!current()) return;
        edit();
        const spec: Spec = {
            run_id: crypto.randomUUID(),
            prompts: [...prompts],
            models: [...models],
            evidence_kind: kind,
        };
        const pin = studio.managed.catalog?.compute?.profile_sha256;
        const headers: Record<string, string> = pin
            ? { "X-Faraday-Profile-SHA256": pin }
            : {};
        checking = true;
        try {
            const plan = await studio.api<Trial>(path + "/preview", {
                method: "POST",
                headers,
                body: JSON.stringify(spec),
            });
            if (!current()) return;
            checkTrial(plan, spec, studio.endpoints);
            quote = { plan, spec, current, headers };
        } catch (error) {
            if (current())
                notice =
                    error instanceof ApiError
                        ? error.message
                        : "Refresh endpoints and check the budget again.";
        } finally {
            checking = false;
        }
    }

    async function run() {
        if (
            !quote ||
            !consent ||
            changed ||
            !selected ||
            running ||
            done ||
            !studio.requireConnection()
        )
            return;
        const { plan, spec, current, headers } = quote;
        if (!current()) return;
        let keyHeaders: ReturnType<typeof trialKeys>;
        try {
            keyHeaders = trialKeys(plan, keys);
        } catch (error) {
            notice =
                error instanceof Error
                    ? error.message
                    : "Check the provider keys.";
            return;
        }
        keys = {};
        consent = false;
        notice = "";
        running = true;
        try {
            for (let i = 0; i < spec.prompts.length * 2; i++) {
                if (!current() || changed || stop) break;
                const item = await studio.api<Receipt>(path + "/requests", {
                    method: "POST",
                    // As for saved comparisons, allow 120 s of generation plus connection checks.
                    timeoutMs: 150000,
                    headers: { ...headers, ...keyHeaders(i) },
                    body: JSON.stringify(trialBody(plan, spec, i)),
                });
                if (!current()) return;
                checkReceipt(plan, i, item);
                receipts = [...receipts, item];
            }
            if (receipts.length < spec.prompts.length * 2)
                notice =
                    "Stopped early. Completed requests still count toward usage.";
        } catch {
            notice =
                "Interrupted. A request may have been charged. Check request history before starting again. Nothing was retried.";
        } finally {
            running = false;
            done = true;
            if (!current()) {
                receipts = [];
                notice = "The workspace changed. Check request history.";
            }
        }
    }
</script>

{#if running}
    <p role="status">
        Comparing replies · {receipts.length} of {prompts.length * 2} requests complete
    </p>
    <Progress
        aria-label="Trial requests"
        value={receipts.length}
        max={prompts.length * 2}
    />
    <Button variant="outline" disabled={stop} onclick={() => (stop = true)}>
        {stop ? "Stopping…" : "Stop after this request"}
    </Button>
{:else if done && quote}
    {#if quote.current()}
        <TrialResults spec={quote.spec} {receipts} />
    {/if}
    <Button variant="outline" onclick={back}>
        Discard trial and return to prompts
    </Button>
{:else if quote}
    {@const plan = quote.plan}
    {@const providers = trialProviders(plan)}
    <div class="flex flex-wrap items-center justify-between gap-2">
        <strong>
            {prompts.length * 2} requests · {usd(plan.hold_usd)} combined hold
        </strong>
        <Button variant="outline" size="sm" onclick={edit}>Edit models</Button>
    </div>
    <p class="text-muted-foreground">
        Up to {plan.max_tokens} output tokens each. A hold reserves budget. Your provider
        may bill separately.
    </p>
    <div class="grid gap-3 sm:grid-cols-2">
        {#each plan.endpoints as e (e.name)}
            <div
                class="min-w-0 space-y-1 rounded-lg border p-3 text-xs [overflow-wrap:anywhere]"
            >
                <strong class="text-sm">{e.name}</strong>
                <p>{e.model} · {e.revision}</p>
                <p>{e.destination}</p>
                <p>Data policy · {e.data_policy}</p>
                <p>{e.budget} · {usd(e.hold_usd)} per request</p>
                <p>
                    {e.personal_provider
                        ? "Your " +
                          comparisonProviders.get(e.personal_provider) +
                          " key"
                        : "Workspace credentials"}
                </p>
            </div>
        {/each}
    </div>
    <details>
        <summary class="cursor-pointer">
            Review {prompts.length}
            {kind === "customer" ? "company" : "synthetic"}
            {prompts.length === 1 ? "prompt" : "prompts"}
        </summary>
        <ol
            class="mt-2 max-h-48 list-decimal overflow-auto pl-6 text-xs [overflow-wrap:anywhere]"
        >
            {#each prompts as prompt, i (i)}<li class="py-1">
                    {prompt}
                </li>{/each}
        </ol>
    </details>
    {#if changed || !selected}
        <p role="alert">
            The workspace, endpoint or budget changed. Check the trial again.
        </p>
    {:else}
        {#if providers.length}
            <p class="text-xs text-muted-foreground">
                Studio sends each key only with requests to its provider. Keys
                are not saved.
            </p>
        {/if}
        {#each providers as provider (provider)}
            <label class="block font-medium">
                {comparisonProviders.get(provider)} API key
                <input
                    type="password"
                    autocomplete="off"
                    spellcheck="false"
                    class="mt-1 block w-full rounded-md border bg-background p-2"
                    bind:value={keys[provider]}
                />
            </label>
        {/each}
        <label class="flex items-start gap-2">
            <input type="checkbox" class="mt-1" bind:checked={consent} />
            I approve sending these {kind === "customer"
                ? "company"
                : "synthetic"} prompts to both providers and reserving {usd(
                plan.hold_usd,
            )} for {prompts.length * 2} requests.
        </label>
        <Button
            disabled={!consent || providers.some((p) => !keys[p])}
            onclick={run}
        >
            Run comparison in this tab
        </Button>
    {/if}
{:else}
    <h3 class="font-medium">Compare in this tab</h3>
    <p>
        Choose two endpoints with capture off. The providers receive the same
        prompts. Studio saves request usage only. Replies and votes disappear
        when you leave.
    </p>
    <div class="grid gap-3 sm:grid-cols-2">
        {#each ["First model", "Second model"] as title, i (title)}
            <label class="min-w-0 font-medium">
                {title}
                <select
                    class="mt-1 block w-full min-w-0 rounded-md border bg-background p-2"
                    disabled={checking}
                    bind:value={models[i]}
                    onchange={() => (notice = "")}
                >
                    <option value="">Choose a model</option>
                    {#each endpoints as e (e.config.name)}
                        {@const name = e.config.name}
                        {@const enough = trialCapacity(e, prompts.length)}
                        <option
                            value={name}
                            disabled={name === models[1 - i] || !enough}
                        >
                            {labels(name) === name
                                ? name
                                : labels(name) + " · " + name}
                            {enough
                                ? personal(e)
                                    ? " · Your " + personal(e) + " key"
                                    : ""
                                : " · Not enough requests"}
                        </option>
                    {/each}
                </select>
            </label>
        {/each}
    </div>
    <div class="flex flex-wrap gap-3">
        <Button disabled={checking || !selected} onclick={preview}>
            {checking ? "Checking…" : "Check trial budget"}
        </Button>
        <Button variant="outline" disabled={checking} onclick={back}>
            Back to prompts
        </Button>
    </div>
{/if}
{#if notice}<p role="alert">{notice}</p>{/if}
