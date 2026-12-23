<script lang="ts">
    import CircleCheckIcon from "@lucide/svelte/icons/circle-check";
    import LockIcon from "@lucide/svelte/icons/lock";
    import type { EvalCheck } from "./eval-check.ts";

    let { report }: { report: EvalCheck } = $props();
    const splits = [
        ["train", "Training", "fill-primary"],
        ["dev", "Development", "fill-teal-600"],
        ["test", "Final test", "fill-slate-400"],
    ] as const;
    const total = $derived(
        report.counts.train + report.counts.dev + report.counts.test,
    );
    const c = $derived(report.controls);
    const rate = $derived(Math.round((100 * c.constant_hits) / c.checked));
</script>

<section
    class="my-4 overflow-hidden rounded-lg border text-sm"
    aria-label="Evaluation checks"
>
    <div
        class="flex flex-wrap items-center justify-between gap-2 border-b bg-muted/30 px-4 py-3"
    >
        <h3 class="flex items-center gap-2 font-medium">
            <CircleCheckIcon
                class="size-4 text-emerald-700 dark:text-emerald-400"
            />
            Grader checked
        </h3>
        <span class="text-xs text-muted-foreground">
            {report.metric === "json_match" ? "JSON match" : "Exact match"} · No model
            calls
        </span>
    </div>
    <div class="px-4 pt-4">
        <svg
            aria-hidden="true"
            class="h-2.5 w-full overflow-hidden rounded-sm"
            viewBox={"0 0 " + total + " 1"}
            preserveAspectRatio="none"
        >
            {#each splits as [key, , color] (key)}
                <rect
                    class={color}
                    x={key === "train"
                        ? 0
                        : key === "dev"
                          ? report.counts.train
                          : total - report.counts.test}
                    y="0"
                    width={report.counts[key]}
                    height="1"
                />
            {/each}
        </svg>
    </div>
    <div class="grid grid-cols-1 gap-3 p-4 sm:grid-cols-3">
        {#each splits as [key, label, color] (key)}
            <div
                class="flex flex-wrap items-center justify-between gap-1 sm:block"
            >
                <div class="flex items-center gap-2 text-muted-foreground">
                    <svg aria-hidden="true" class="size-2">
                        <rect width="100%" height="100%" rx="2" class={color} />
                    </svg>
                    {label}
                    {#if key === "test"}<LockIcon class="size-3.5" />{/if}
                </div>
                <div class="flex items-baseline gap-2 tabular-nums">
                    <strong class="text-xl font-semibold">
                        {report.counts[key]}
                    </strong>
                    <span class="text-xs text-muted-foreground">
                        {report.group_counts[key]}
                        {report.group_counts[key] === 1 ? "group" : "groups"}
                    </span>
                </div>
            </div>
        {/each}
    </div>
    <div class="space-y-2 border-t px-4 py-3">
        <p class="flex flex-wrap items-baseline justify-between gap-2">
            <span class="font-medium">
                Always guessing the most common training answer
            </span>
            <strong class="tabular-nums">
                {c.constant_hits} of {c.checked} ({rate}%)
            </strong>
        </p>
        {#if c.checked === 1}
            <p class="font-medium text-amber-800 dark:text-amber-300">
                One development example can only score 0% or 100%. Add more
                independent groups before comparing models.
            </p>
        {:else if c.distinct_train_answers === 1 || c.distinct_dev_answers === 1}
            <p class="font-medium text-amber-800 dark:text-amber-300">
                {c.distinct_train_answers === 1
                    ? "Every training answer is identical."
                    : "Every development answer is identical."}
                Add examples with other outcomes before trusting a score.
            </p>
        {:else if rate >= 80}
            <p class="font-medium text-amber-800 dark:text-amber-300">
                A single answer covers most cases. Add more examples of rare
                outcomes.
            </p>
        {/if}
        {#if c.new_wording === 0}
            <p class="font-medium text-amber-800 dark:text-amber-300">
                {c.checked === 1
                    ? "The development example repeats training wording."
                    : `All ${c.checked} development examples repeat training wording.`}
                Try different phrasing before relying on the score.
            </p>
        {:else if c.new_wording !== undefined}
            <p class="flex flex-wrap items-baseline justify-between gap-2">
                <span>Development examples with new wording</span>
                <strong class="tabular-nums">
                    {c.new_wording} of {c.checked}
                </strong>
            </p>
        {/if}
        {#if c.checked > 1 && (report.group_counts.dev < 10 || report.group_counts.test < 10)}
            <p class="text-muted-foreground">
                Small sample. Add more independent groups before relying on this
                score.
            </p>
        {/if}
        <details class="text-muted-foreground">
            <summary class="cursor-pointer text-foreground">
                How this was checked
            </summary>
            <p class="mt-2">
                We scored the single guess on development only. Groups stay
                together and inputs are unique.
                {#if c.checked === 1}
                    The grader accepted the approved answer and rejected a wrong
                    answer.
                {:else}
                    The grader accepted all {c.checked} approved development answers
                    and rejected all {c.checked} wrong answers.
                {/if}
                {#if c.new_wording !== undefined}
                    The wording check compares development prompts with training
                    prompts after ignoring numbers, spaces and capitalization.
                {/if}
                {#if report.harbor}
                    Harbor {report.harbor.version} replayed {report.harbor
                        .checked} reference {report.harbor.checked === 1
                        ? "case"
                        : "cases"}.
                {:else}
                    The local grader ran without Harbor.
                {/if}
                Model accuracy is measured separately. Final test answers were never
                scored.
            </p>
            <p class="mt-2 font-mono text-xs break-all">
                Development set · {report.dev_sha256.slice(0, 12)}
            </p>
        </details>
    </div>
</section>
