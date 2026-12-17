<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import { outcome, type TrialCase } from "./cpu-trial.ts";

    let {
        examples,
        useInput,
    }: { examples: TrialCase[]; useInput: (text: string) => void } = $props();
    type Selection = "all" | ReturnType<typeof outcome>;
    const names = {
        fixed: "Fixed",
        regressed: "New errors",
        missed: "Both missed",
        both: "Both correct",
        all: "All cases",
    };
    const filters: Selection[] = [
        "all",
        "fixed",
        "regressed",
        "missed",
        "both",
    ];
    const cases = $derived(
        examples.map((e, i) => ({ ...e, position: i + 1, kind: outcome(e) })),
    );
    let selected = $state<Selection>();
    let index = $state(0);
    const filter = $derived(
        selected ??
            (cases.some((c) => c.kind === "regressed")
                ? "regressed"
                : cases.some((c) => c.kind === "missed")
                  ? "missed"
                  : cases.some((c) => c.kind === "fixed")
                    ? "fixed"
                    : "all"),
    );
    const subset = $derived(
        cases.filter((c) => filter === "all" || c.kind === filter),
    );
    const current = $derived(subset[index]);
</script>

<section class="space-y-3 border-t p-4" aria-label="Development cases">
    <div class="flex flex-wrap items-center justify-between gap-2">
        <select
            aria-label="Show cases"
            value={filter}
            class="h-8 max-w-full rounded-md border bg-background px-2 text-sm"
            onchange={(e) => {
                selected = e.currentTarget.value as Selection;
                index = 0;
            }}
        >
            {#each filters as key (key)}
                {@const count =
                    key === "all"
                        ? cases.length
                        : cases.filter((c) => c.kind === key).length}
                <option value={key} disabled={!count}>
                    {names[key]} · {count}
                </option>
            {/each}
        </select>
        <div class="flex items-center gap-2">
            <span class="text-xs text-muted-foreground tabular-nums">
                {index + 1} of {subset.length}
            </span>
            <Button
                size="sm"
                variant="outline"
                disabled={!index}
                onclick={() => index--}
            >
                Previous
            </Button>
            <Button
                size="sm"
                variant="outline"
                disabled={index + 1 >= subset.length}
                onclick={() => index++}
            >
                Next
            </Button>
        </div>
    </div>
    {#if current}
        <div
            aria-live="polite"
            class="grid min-w-0 items-start gap-3 @lg:grid-cols-2"
        >
            <div class="min-w-0">
                <h5 class="mb-1.5 text-xs font-medium text-muted-foreground">
                    Input · Case {current.position}
                </h5>
                <pre
                    class="max-h-56 overflow-auto rounded-md bg-muted/60 p-3 text-xs leading-relaxed wrap-anywhere whitespace-pre-wrap">{current.input}</pre>
                <Button
                    size="sm"
                    variant="link"
                    class="px-0"
                    onclick={() => useInput(current.input)}
                >
                    Edit and try this input
                </Button>
            </div>
            <div class="grid min-w-0 gap-2.5">
                <div>
                    <h5 class="mb-1 text-xs font-medium text-muted-foreground">
                        Expected answer
                    </h5>
                    <code
                        class="block text-xs wrap-anywhere whitespace-pre-wrap"
                    >
                        {current.expected}
                    </code>
                </div>
                {#each ["baseline", "candidate"] as key (key)}
                    {@const first = key === "baseline"}
                    {@const correct = first
                        ? current.baseline_correct
                        : current.candidate_correct}
                    <div class="border-t pt-2">
                        <div
                            class="mb-1 flex flex-wrap justify-between gap-1 text-xs"
                        >
                            <span class="font-medium">
                                {first ? "Baseline" : "Candidate"}
                            </span>
                            <span
                                class={correct
                                    ? "text-emerald-700 dark:text-emerald-400"
                                    : "text-destructive"}
                            >
                                {correct ? "Correct" : "Incorrect"}
                            </span>
                        </div>
                        <code
                            class="block text-xs wrap-anywhere whitespace-pre-wrap"
                        >
                            {(first ? current.baseline : current.candidate) ??
                                "No answer"}
                        </code>
                    </div>
                {/each}
            </div>
        </div>
    {/if}
</section>
