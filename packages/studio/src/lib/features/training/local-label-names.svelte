<script lang="ts">
    import type { LabelName, Trial } from "./local-lora.ts";

    let {
        trial,
        disabled,
        draft = $bindable(),
        warning,
    }: {
        trial: Trial;
        disabled: boolean;
        draft?: LabelName[] | null;
        warning: string;
    } = $props();
    const active = $derived(draft === undefined ? trial.label_names : draft);
    const hint = $props.id();
    let previous = $state<LabelName[]>();

    function toggle() {
        if (active) {
            previous = active;
            draft = null;
        } else {
            draft =
                previous ??
                trial.label_names ??
                trial.coverage
                    ?.filter((row) => row.train > 0)
                    .map(({ label }) => ({ label, name: "" }));
        }
    }
</script>

<div class="grid min-w-0 gap-2 rounded-lg border px-3 py-2.5 text-sm">
    <label class="flex w-fit cursor-pointer items-center gap-2 font-medium">
        <input
            type="checkbox"
            class="accent-primary"
            checked={!!active}
            onchange={toggle}
            {disabled}
        />
        Train with label names
    </label>
    {#if active}
        <p class="text-xs text-muted-foreground">
            Use short names for training. Predictions still return your original
            labels.
        </p>
        <div class="grid max-h-64 gap-2 overflow-y-auto p-0.5">
            {#each active as pair (pair.label)}
                <label
                    class="grid min-w-0 grid-cols-[minmax(4rem,1fr)_minmax(0,3fr)] items-center gap-3"
                >
                    <span class="font-mono text-xs wrap-anywhere">
                        {pair.label}
                    </span>
                    <input
                        aria-label={"Name for " + pair.label}
                        aria-describedby={hint}
                        class="min-w-0 rounded-md border bg-background px-3 py-1.5"
                        placeholder="Short name"
                        autocomplete="off"
                        spellcheck="false"
                        maxlength="32"
                        value={pair.name}
                        {disabled}
                        oninput={(e) => {
                            const name = e.currentTarget.value;
                            draft = active?.map((item) =>
                                item.label === pair.label
                                    ? { ...item, name }
                                    : item,
                            );
                        }}
                    />
                </label>
            {/each}
        </div>
        <p
            id={hint}
            role="status"
            class="text-xs text-muted-foreground"
            class:text-destructive={!!warning &&
                active.every((pair) => pair.name.trim())}
        >
            {warning ||
                (draft
                    ? "Names apply to the next run."
                    : "Saved with this adapter.")}
        </p>
    {:else}
        <p class="text-xs text-muted-foreground">
            {#if trial.label_names}The next run will use your original labels.{:else}Give
                codes like B04 a name like Billing. Keep the codes in results.{/if}
        </p>
    {/if}
</div>
