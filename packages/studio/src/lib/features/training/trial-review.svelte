<script module lang="ts">
    export interface Loss {
        position: number;
        reason: string;
        step?: number;
    }

    export interface Review {
        case_refs?: { stage: string; position: number; case_id: string }[];
        diagnosis?: {
            stage: string;
            trial: number | null;
            reason: string;
            proposal: string;
            suggested_change?: { from: number; to: number } | null;
            stop_rule: string;
            spend: {
                estimate_usd: string | null;
                previous_hold_cents: number | null;
                note: string;
            };
        };
    }
</script>

<script lang="ts">
    import CaseComparison from "./case-comparison.svelte";

    type Verdict = {
        regressions: number;
        losses?: Loss[];
    };
    type Trial = Verdict & { number: number; parent?: number | null };
    let {
        run,
    }: {
        run: Review & {
            plan: { run_id: string };
            history: Trial[];
            confirmation: (Verdict & { challenger: number }) | null;
        };
    } = $props();

    const reason: Record<string, string> = {
        lost_pass: "Previously correct",
        incorrect: "Incorrect answer",
        preference: "Incorrect preference",
        truncated: "Incomplete reply",
        invalid_action: "Invalid action",
        incomplete_tools: "Missing tool call",
        extra_tool: "Unexpected tool call",
        wrong_tool: "Wrong tool",
        wrong_arguments: "Wrong arguments",
        step_limit: "Step limit",
        worker_error: "Worker stopped",
        model_error: "Model error",
        no_reward_signal: "No reward signal",
        no_gain: "No improvement",
        below_target: "Accuracy below target",
        regression: "Regression",
        too_slow: "Latency above limit",
        required_miss: "Required check failed",
        perfect: "Baseline passed every case",
        source_changed: "Source changed",
        timeout: "Time limit reached",
    };
    const problems = $derived([
        ...run.history
            .filter((r) => r.regressions > 0)
            .map((r) => ({
                stage: "search",
                trial: r.number,
                title:
                    "Trial " +
                    r.number +
                    (r.parent != null
                        ? " vs " +
                          (r.parent === 0 ? "base" : "trial " + r.parent)
                        : ""),
                row: r as Verdict,
            })),
        ...(run.confirmation?.regressions
            ? [
                  {
                      stage: "confirmation",
                      trial: run.confirmation.challenger,
                      title:
                          "Confirmation · Trial " + run.confirmation.challenger,
                      row: run.confirmation as Verdict,
                  },
              ]
            : []),
    ]);
    const refs = $derived(
        new Map(
            run.case_refs?.map((ref) => [
                ref.stage + "-" + ref.position,
                ref.case_id,
            ]),
        ),
    );
    const advice = $derived(run.diagnosis);
    const groups = $state<Record<string, HTMLDetailsElement>>({});
    const expanded = $state<Record<string, boolean>>({});
    export function reveal(stage: string, trial: number) {
        const group = groups[stage + trial];
        if (!group) return;
        group.open = true;
        group.querySelector("summary")?.focus({ preventScroll: true });
        group.scrollIntoView({ block: "center" });
    }
</script>

{#if problems.length || advice}
    <section
        aria-label="Run analysis"
        class="grid min-w-0 gap-3 rounded-lg border bg-muted/20 p-3 text-sm"
    >
        {#if advice}
            <div class="space-y-1">
                <h4 class="font-medium">
                    {reason[advice.reason] ?? "Review run"}
                    {#if advice.trial != null}
                        · Trial {advice.trial} in {advice.stage}
                    {/if}
                </h4>
                <p>{advice.proposal}</p>
                {#if advice.suggested_change}
                    <p class="text-xs">
                        Separate experiment · Try a learning rate of
                        <strong>{advice.suggested_change.to}</strong>
                        instead of {advice.suggested_change.from}, with the same
                        examples and rank.
                    </p>
                {/if}
            </div>
        {/if}
        {#each problems as item (item.title)}
            <details
                bind:this={groups[item.stage + item.trial]}
                ontoggle={(event) => {
                    expanded[item.stage + item.trial] =
                        event.currentTarget.open;
                }}
                class="min-w-0 rounded-md border bg-background p-2.5 text-xs"
            >
                <summary class="cursor-pointer font-medium">
                    {item.title} · {item.row.regressions}
                    {item.row.regressions === 1 ? "lost pass" : "lost passes"}
                </summary>
                {#if item.row.losses?.length}
                    <ul class="mt-2 divide-y">
                        {#each item.row.losses as loss (loss.position)}
                            {@const caseId = refs.get(
                                item.stage + "-" + loss.position,
                            )}
                            <li class="py-2">
                                <span class="font-medium">
                                    Case {loss.position}{#if loss.step}
                                        · Step {loss.step}{/if}
                                </span>
                                · {reason[loss.reason] ?? "Lost pass"}
                                {#if caseId}
                                    <code
                                        class="mt-1 block break-all text-muted-foreground select-all"
                                    >
                                        {caseId}
                                    </code>
                                    {#if expanded[item.stage + item.trial]}
                                        <CaseComparison
                                            runId={run.plan.run_id}
                                            {caseId}
                                            stage={item.stage}
                                            trial={item.trial}
                                            position={loss.position}
                                            reason={reason[loss.reason] ??
                                                "Lost pass"}
                                        />
                                    {/if}
                                {/if}
                            </li>
                        {/each}
                    </ul>
                    {#if item.row.losses.length < item.row.regressions}
                        <p>
                            Showing the first {item.row.losses.length} lost passes.
                        </p>
                    {/if}
                    {#if !refs.size}
                        <p>
                            Original case IDs could not be verified. Numbers
                            refer to this split.
                        </p>
                    {/if}
                {:else}
                    <p class="mt-2">
                        Only the total is available for this trial.
                    </p>
                {/if}
            </details>
        {/each}
        {#if advice}
            <div class="space-y-1 text-xs text-muted-foreground">
                <p>{advice.stop_rule}</p>
                {#if advice.spend.previous_hold_cents != null}
                    <p class="font-medium text-foreground">
                        {#if advice.spend.estimate_usd != null}
                            ${Number(advice.spend.estimate_usd).toFixed(4)} at the
                            same rate and runtime
                        {:else}
                            Cost estimate unavailable
                        {/if}
                        · ${(advice.spend.previous_hold_cents / 100).toFixed(2)} prior
                        hold
                    </p>
                {/if}
                <p>{advice.spend.note}</p>
            </div>
        {/if}
    </section>
{/if}
