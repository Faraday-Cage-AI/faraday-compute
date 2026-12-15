<script lang="ts">
    import BoxesIcon from "@lucide/svelte/icons/boxes";
    import { Switch } from "#lib/components/ui/switch/index.js";
    import { NativeSelect } from "#lib/components/ui/native-select/index.js";
    import { useStudio } from "#lib/state/context.ts";
    import type { BenchmarkSetup } from "./eval-check.ts";

    let {
        setup = $bindable(),
        disabled = false,
    }: {
        setup: BenchmarkSetup | null;
        disabled?: boolean;
    } = $props();
    const studio = useStudio();
    const options = $derived(
        studio.endpoints.filter((e) => e.enabled && e.config?.name),
    );
    const uid = $props.id();
</script>

<section aria-label="Benchmark setup" class="my-3 rounded-lg border text-sm">
    <div class="flex items-center gap-3 p-3">
        <BoxesIcon class="size-4 shrink-0 text-muted-foreground" />
        <div class="min-w-0 flex-1">
            <label class="cursor-pointer font-medium" for={uid}>
                Build a reusable evaluation environment
            </label>
            <p class="text-xs text-muted-foreground">
                Keep a separate copy of the approved tasks and their splits.
            </p>
        </div>
        <Switch
            id={uid}
            checked={!!setup}
            {disabled}
            onCheckedChange={(v) =>
                (setup = v
                    ? {
                          model:
                              options.length === 1
                                  ? (options[0].config?.name ?? "")
                                  : "",
                          improve: false,
                      }
                    : null)}
        />
    </div>
    {#if setup}
        <div class="space-y-3 border-t bg-muted/20 p-3">
            {#if options.length}
                <label class="flex flex-wrap items-center gap-2">
                    <span class="mr-auto">Benchmark model</span>
                    <NativeSelect
                        class="max-w-full min-w-0"
                        value={setup.model}
                        {disabled}
                        onchange={(e) =>
                            (setup = {
                                model: e.currentTarget.value,
                                improve: false,
                            })}
                    >
                        <option value="">Choose later</option>
                        {#each options as e (e.config?.name)}
                            <option value={e.config?.name}>
                                {e.config?.name} · {e.config?.model}
                            </option>
                        {/each}
                    </NativeSelect>
                </label>
            {:else}
                <p>Connect a model later to run the benchmark.</p>
            {/if}
            {#if setup.model}
                <div class="flex items-center justify-between gap-2">
                    <label class="cursor-pointer" for={uid + "-improve"}>
                        Try to improve the prompt
                    </label>
                    <Switch
                        id={uid + "-improve"}
                        checked={setup.improve}
                        {disabled}
                        onCheckedChange={(v) => {
                            if (setup) setup.improve = v;
                        }}
                    />
                </div>
                <p class="text-xs text-muted-foreground">
                    Up to 5 development tasks{setup.improve
                        ? " with the original prompt and two alternatives"
                        : ""}. Review the budget before running.
                </p>
            {/if}
        </div>
    {/if}
</section>
