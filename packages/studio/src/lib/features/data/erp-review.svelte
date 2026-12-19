<script lang="ts">
    import type { ErpTask, Exercise } from "./erp-bench.ts";
    const groupName = $props.id();
    let {
        tasks,
        mode,
        change,
        disabled,
        jump,
    }: {
        tasks: ErpTask[];
        mode: Exercise;
        change: (mode: Exercise) => void;
        disabled: boolean;
        jump: (index: number) => void;
    } = $props();
    const choices = ["orders", "audit"] as const;
    const groups = $derived(new Set(tasks.map((t) => t.pattern)).size);
</script>

<div class="grid min-w-0 gap-3 text-sm">
    <h3 class="font-semibold">
        ERP-Bench · {tasks.length}
        {tasks.length === 1 ? "task" : "tasks"}
    </h3>
    <fieldset class="grid gap-2" {disabled}>
        <legend class="mb-2 font-medium">What should the model do?</legend>
        {#each choices as option (option)}
            <label
                class="flex items-start gap-2 rounded-lg border bg-background p-3"
            >
                <input
                    type="radio"
                    name={groupName}
                    class="mt-1 accent-primary"
                    checked={mode === option}
                    onchange={() => change(option)}
                />
                <span>
                    <span class="block font-medium">
                        {option === "orders" ? "Read orders" : "Audit a plan"}
                    </span>
                    <span class="text-xs text-muted-foreground">
                        {option === "orders"
                            ? "Count orders and units. Find the earliest deadline."
                            : "Total the proposed stock, purchases, builds and unfilled units."}
                    </span>
                </span>
            </label>
        {/each}
    </fieldset>
    <label>
        Find a task
        <select
            class="mt-1 block h-10 w-full min-w-0 truncate rounded-lg border bg-background px-2"
            onchange={(e) => {
                jump(Number(e.currentTarget.value));
                e.currentTarget.value = "";
            }}
        >
            <option value="" disabled selected>Choose a task</option>
            {#each tasks as t, i (t.id)}
                <option value={i}>
                    {t.id} · {t.difficulty} · {t.pattern.replaceAll("_", " ")}
                </option>
            {/each}
        </select>
    </label>
    <p class="text-xs text-muted-foreground">
        {groups}
        {groups === 1 ? "pattern" : "patterns"}. Tasks with the same pattern
        stay in one split.
        {#if groups < 3}
            Select at least three patterns to save.{/if}
    </p>
    <p class="text-xs text-muted-foreground">
        Studio grades JSON answers from these tasks. A full Odoo run uses
        ERP-Bench’s own verifier.
    </p>
</div>
