<script lang="ts">
    import { onMount } from "svelte";
    import { Button } from "#lib/components/ui/button/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import {
        checkSamples,
        type SampleHistory,
        type SamplePlan,
    } from "./samples.ts";

    let {
        id,
        plan,
        current,
        stopped,
    }: {
        id: string;
        plan: SamplePlan;
        current: () => boolean;
        stopped: boolean;
    } = $props();
    const studio = useStudio();
    let data = $state.raw<SampleHistory>();
    let loading = $state(false);
    let error = $state(false);
    let index = $state(0);
    let version = 0;
    let privateRead = $state(false);
    const admin = $derived(studio.workspace?.workspace_role === "admin");
    const messages = {
        pending: "No checks reported yet.",
        unavailable: "No development results were reported.",
        context_limit:
            "A prompt was too long for the model. No samples were generated.",
        expired: "The sampling window ended.",
        running: "More checks are scheduled.",
        interrupted: "Sampling stopped early.",
        complete: "",
    };

    function clear() {
        version++;
        privateRead = false;
        data = undefined;
        error = false;
        loading = false;
    }

    async function load(text = false) {
        clear();
        if (!current() || stopped || (text && !admin)) return;
        const ticket = version;
        const active = () =>
            ticket === version && current() && !stopped && (!text || admin);
        privateRead = text;
        loading = true;
        try {
            const reply = await studio.api<SampleHistory>(
                "/v1/managed-runs/" +
                    id +
                    "/samples" +
                    (text ? "?include_text=true" : ""),
            );
            if (active()) data = checkSamples(reply, id, plan, text);
        } catch {
            if (active()) error = true;
        } finally {
            if (active()) loading = false;
        }
    }

    $effect(() => {
        if (stopped || (!admin && privateRead)) clear();
    });
    onMount(() => {
        const hide = () => {
            if (document.hidden) clear();
        };
        window.addEventListener("offline", clear);
        document.addEventListener("visibilitychange", hide);
        return () => {
            clear();
            window.removeEventListener("offline", clear);
            document.removeEventListener("visibilitychange", hide);
        };
    });
</script>

<section
    aria-label="Development checks"
    class="grid min-w-0 gap-3 rounded-lg border bg-card p-3 text-sm"
>
    <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="font-medium">Development checks</h3>
        {#if !stopped}
            <Button
                size="sm"
                variant="outline"
                disabled={loading}
                onclick={() => load()}
            >
                {loading
                    ? "Checking…"
                    : error
                      ? "Try again"
                      : data
                        ? "Refresh"
                        : "View results"}
            </Button>
        {/if}
    </div>
    <p class="text-xs text-muted-foreground">
        Intermediate weights · {plan.prompts}
        {plan.prompts === 1 ? "prompt" : "prompts"} · Steps {plan.steps.join(
            ", ",
        )}
    </p>
    {#if stopped}
        <p>Results are unavailable for this run.</p>
    {:else if error}
        <p role="alert">
            Couldn’t verify results. Check your connection and access.
        </p>
    {:else if data?.rounds.length}
        {#if messages[data.state]}<p role="status">
                {messages[data.state]}
            </p>{/if}
        <div class="flex flex-wrap items-center gap-2">
            {#each data.rounds[0].answers.keys() as i (i)}
                <Button
                    size="sm"
                    variant={index === i ? "secondary" : "ghost"}
                    aria-pressed={index === i}
                    onclick={() => (index = i)}
                >
                    Prompt {i + 1}
                </Button>
            {/each}
        </div>
        {#if admin}
            {#if data.prompts}
                <p
                    class="max-h-36 overflow-auto rounded-md bg-muted p-2 [overflow-wrap:anywhere] whitespace-pre-wrap"
                >
                    {data.prompts[index]}
                </p>
                <Button variant="outline" size="sm" onclick={() => load()}>
                    Hide text
                </Button>
            {:else}
                <Button variant="outline" size="sm" onclick={() => load(true)}>
                    Show prompts and answers
                </Button>
            {/if}
        {/if}
        <ol class="divide-y">
            {#each data.rounds as round (round.step)}
                {@const answer = round.answers[index]}
                <li class="grid gap-2 py-2">
                    <div
                        class="flex flex-wrap items-baseline justify-between gap-1"
                    >
                        <span class="font-medium tabular-nums">
                            Step {round.step}
                        </span>
                        <span class="text-xs text-muted-foreground">
                            {answer.matched ? "Matched" : "Different"} · {answer.tokens}
                            {answer.tokens === 1
                                ? "token"
                                : "tokens"}{answer.at_limit
                                ? " · Token limit"
                                : ""}
                        </span>
                    </div>
                    {#if admin && data.prompts}
                        <p
                            class="max-h-40 overflow-auto [overflow-wrap:anywhere] whitespace-pre-wrap"
                        >
                            {answer.text || "Empty answer"}
                        </p>
                    {/if}
                </li>
            {/each}
        </ol>
        <p class="text-xs text-muted-foreground">
            Only the final evaluation decides whether the model passes.
        </p>
    {:else if data}
        <p role="status">{messages[data.state]}</p>
    {/if}
    {#if plan.delivery === "after_training" && !data?.rounds.length && !stopped && !error}
        <p class="text-xs text-muted-foreground">
            SageMaker returns these results after training.
        </p>
    {/if}
</section>
