<script lang="ts">
    import { Button } from "#lib/components/ui/button/index.js";
    import type { Trial } from "./local-lora.ts";
    import type { ModelChoice } from "./local-choice.ts";
    import Arrow from "@lucide/svelte/icons/arrow-right";

    let {
        trial,
        choice,
        busy,
        canSelect,
        onselect,
        download,
    }: {
        trial: Trial;
        choice: ModelChoice;
        busy: boolean;
        canSelect: boolean;
        onselect: () => void;
        download: (id: string) => void;
    } = $props();
    let reviewing = $state(false);
    let acknowledged = $state(false);
    const losses = $derived(choice.losses);
    const count = $derived(trial.recipe.cases);

    function label(
        code: string | null | undefined,
        model: ModelChoice["current"],
    ) {
        if (!code) return "No answer";
        const name = model.names?.find((x) => x.label === code)?.name;
        return name && name !== code ? name + " · " + code : code;
    }
</script>

<section
    aria-label="Choose a model"
    class="grid min-w-0 gap-3 rounded-xl border bg-background p-4 text-sm"
>
    <div class="grid grid-cols-2 gap-3">
        {#each [choice.current, choice.other] as model, index (model.run)}
            <div
                class="grid min-w-0 content-start gap-1"
                class:border-l={index === 1}
                class:pl-3={index === 1}
            >
                <div class="flex flex-wrap items-center gap-1.5">
                    <span class="font-medium">
                        {index === 0
                            ? "Current model"
                            : choice.newer
                              ? "Earlier model"
                              : "New model"}
                    </span>
                </div>
                {#if trial.can_calculate_balance}
                    <span class="text-xs text-muted-foreground">
                        {(
                            model.run === trial.result_id
                                ? trial.result_balance
                                : trial.earlier_balance
                        )
                            ? "With order balance"
                            : "Original inputs"}
                    </span>
                {/if}
                <p
                    class="text-xl font-semibold tracking-tight tabular-nums"
                    class:text-primary={index === 0}
                >
                    {model.correct}<span
                        class="text-sm font-normal text-muted-foreground"
                    >
                        / {count}
                    </span>
                </p>
                <div
                    class="flex flex-col items-start gap-1 text-xs text-muted-foreground sm:flex-row sm:items-baseline sm:gap-2"
                >
                    <code>{model.run.slice(0, 8)}</code>
                    <button
                        type="button"
                        disabled={busy}
                        class="cursor-pointer text-primary hover:underline disabled:opacity-50"
                        aria-label={index
                            ? "Download alternative adapter"
                            : "Download current adapter"}
                        onclick={() => download(model.run)}
                    >
                        Download
                    </button>
                </div>
            </div>
        {/each}
    </div>
    <div
        class="flex flex-wrap items-center justify-between gap-2 border-t pt-3"
    >
        <div class="text-xs text-muted-foreground">
            <p class="font-medium text-foreground">
                If you switch · {choice.fixes}
                {choice.fixes === 1 ? "fix" : "fixes"} ·
                <span class:text-destructive={losses.length > 0}>
                    {losses.length} new {losses.length === 1
                        ? "error"
                        : "errors"}
                </span>
            </p>
            <p>Based on {count} development cases.</p>
        </div>
        <Button
            variant="outline"
            size="sm"
            aria-expanded={reviewing}
            disabled={busy}
            onclick={() => {
                reviewing = !reviewing;
                acknowledged = false;
            }}
        >
            {reviewing
                ? "Cancel"
                : choice.newer
                  ? "Review rollback"
                  : "Review switch"}
        </Button>
    </div>
    {#if reviewing}
        {#if losses.length > 0}
            <p class="text-xs font-medium">
                These cases would go from correct to incorrect
            </p>
            <ul
                class="max-h-52 divide-y overflow-auto rounded-lg border px-3 text-xs"
                aria-label="Cases that would regress"
            >
                {#each losses as row (row.order)}
                    <li class="grid gap-1.5 py-2 wrap-anywhere">
                        {row.order}
                        <span
                            class="flex flex-wrap items-center gap-2 font-medium"
                        >
                            {label(row.expected, choice.current)}
                            <Arrow class="size-3" aria-hidden="true" />
                            <span class="text-destructive">
                                {label(row.wrong, choice.other)}
                            </span>
                        </span>
                    </li>
                {/each}
            </ul>
            <label class="flex items-start gap-2 text-xs">
                <input
                    type="checkbox"
                    class="mt-0.5 accent-primary"
                    disabled={busy}
                    bind:checked={acknowledged}
                />
                {losses.length === 1
                    ? "I reviewed this regression."
                    : "I reviewed all " + losses.length + " regressions."}
            </label>
        {/if}
        <div class="flex flex-wrap items-center justify-between gap-2">
            <p class="text-xs text-muted-foreground">
                Changes local predictions only. You can switch back.
            </p>
            <Button
                size="sm"
                disabled={busy ||
                    !canSelect ||
                    (!!losses.length && !acknowledged)}
                onclick={onselect}
            >
                {choice.newer ? "Restore earlier model" : "Use new model"}
            </Button>
        </div>
    {/if}
</section>
