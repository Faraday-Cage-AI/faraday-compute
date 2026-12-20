<script lang="ts">
    import { useStudio } from "#lib/state/context.ts";

    interface Score {
        correct: number;
        total: number;
        p95_ms: number;
    }
    interface Step {
        step: number;
        tool: number;
        arguments: number;
        result: string;
        fixture: "order" | "code" | "stock-low" | "stock-full" | null;
        public_fields?: string;
    }
    interface Comparison {
        run_id: string;
        case_id: string;
        stage: string;
        trial: number;
        reference_trial: number;
        position: number;
        reference: Score;
        candidate: Score;
        failure: {
            position: number;
            step?: number;
            selected_call?: number;
            token?: { index: number; probability: number };
        };
        steps: Step[];
    }
    let {
        runId,
        stage,
        trial,
        position,
        caseId,
        reason,
    }: {
        runId: string;
        stage: string;
        trial: number;
        position: number;
        caseId: string;
        reason: string;
    } = $props();
    const studio = useStudio();
    let pending = $state(false);
    let data = $state<Comparison>();
    let unavailable = $state(false);
    async function toggle() {
        if (data) {
            data = undefined;
            return;
        }
        if (pending) return;
        pending = true;
        unavailable = false;
        const epoch = studio.epoch;
        try {
            const query = new URLSearchParams({
                stage,
                trial: String(trial),
                position: String(position),
                case_id: caseId,
            });
            const value = await studio.api<Comparison>(
                "/v1/improvements/" + runId + "/case?" + query,
            );
            if (epoch !== studio.epoch || !studio.connected) return;
            if (
                value.run_id !== runId ||
                value.case_id !== caseId ||
                value.stage !== stage ||
                value.trial !== trial ||
                value.position !== position ||
                value.failure.position !== position
            )
                throw new Error();
            data = value;
        } catch {
            unavailable = true;
        } finally {
            pending = false;
        }
    }
    const name = (n: number) => (n === 0 ? "Base" : "Trial " + n);
    function tool(s: Step) {
        if (s.fixture === "order") return "erp.get_order";
        if (s.fixture === "code") return "code.read_function";
        if (s.fixture?.startsWith("stock-")) return "stock";
        return "Tool " + s.tool;
    }
    function fields(s: Step) {
        if (s.fixture === "stock-full" || s.fixture === "stock-low")
            return "{} → " + s.fixture.slice(6);
        if (s.public_fields) return s.public_fields;
        return (
            s.arguments +
            (s.arguments === 1 ? " argument" : " arguments") +
            " → " +
            s.result +
            " · Values hidden"
        );
    }
</script>

<button
    type="button"
    class="mt-1 cursor-pointer py-1 font-medium text-primary hover:underline"
    aria-expanded={!!data}
    disabled={pending}
    onclick={toggle}
>
    {pending
        ? "Checking source…"
        : data
          ? "Hide comparison"
          : "Compare checkpoints"}
</button>
{#if unavailable}
    <p role="status" class="mt-1 text-muted-foreground">
        Could not verify this case. Reopen the run to check access.
    </p>
{:else if data}
    {@const failure = data.failure}
    {@const expected = data.steps.find((s) => s.step === failure.step)}
    {@const picked = data.steps.find((s) => s.step === failure.selected_call)}
    <section
        aria-label="Checkpoint comparison"
        class="mt-2 min-w-0 space-y-2 text-xs"
    >
        <div class="grid grid-cols-2 gap-2">
            {#each [data.reference, data.candidate] as score, i (i)}
                <div
                    class="min-w-0 space-y-1 rounded-md border p-2 wrap-anywhere"
                >
                    <div class="font-medium">
                        {name(i ? data.trial : data.reference_trial)}
                    </div>
                    <div class="font-medium" class:text-destructive={i === 1}>
                        {i ? "Failed" : "Passed"}
                    </div>
                    {#if i === 0 && expected}
                        <code>{tool(expected)}</code>
                    {:else if i === 1}
                        <span>{reason}</span>
                        {#if picked}<code class="block">{tool(picked)}</code>
                        {:else if failure.selected_call === 0}<span
                                class="block"
                            >
                                Unlisted tool
                            </span>{/if}
                    {/if}
                    <p class="text-muted-foreground">
                        {score.correct}/{score.total} correct · p95 {score.p95_ms.toFixed(
                            1,
                        )} ms
                    </p>
                </div>
            {/each}
        </div>
        <p class="text-muted-foreground">
            Case score 1 → 0 · Accuracy and latency cover the {stage} set.
        </p>
        {#if data.steps.length}
            <p class="font-medium">Recorded steps</p>
            <ol class="space-y-1">
                {#each data.steps as step (step.step)}
                    <li
                        class="rounded border p-2 wrap-anywhere"
                        class:border-destructive={step.step === failure.step}
                    >
                        <div class="font-medium">
                            {step.step} · {tool(step)}{step.step ===
                            failure.step
                                ? " · First difference"
                                : ""}
                        </div>
                        <code class="block text-muted-foreground">
                            {fields(step)}
                        </code>
                    </li>
                {/each}
            </ol>
        {/if}
        {#if failure.token}
            <p>
                Lowest probability in the failed action · Token {failure.token
                    .index} · {(100 * failure.token.probability).toFixed(2)}%
            </p>
        {:else}
            <p class="text-muted-foreground">
                Token probabilities unavailable for this run.
            </p>
        {/if}
    </section>
{/if}
